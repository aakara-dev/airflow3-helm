"""pod_mutation_hook: every launched pod is forced back into its team's isolation."""

from __future__ import annotations

import airflow_local_settings as pol
import pytest
from airflow.exceptions import AirflowClusterPolicyViolation
from kubernetes.client import models as k8s


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("AIRFLOW_PLATFORM_TEAM_ENVS", "cat_dev,dog_uat")


def _pod(dag_id: str | None = "cat_dev_load", *, where: str = "annotation", **spec) -> k8s.V1Pod:
    meta = {"name": "p", "labels": {"component": "worker"}, "annotations": {}}
    if dag_id is not None:
        (meta["annotations"] if where == "annotation" else meta["labels"])["dag_id"] = dag_id
    containers = spec.pop("containers", [k8s.V1Container(name="base")])
    return k8s.V1Pod(metadata=k8s.V1ObjectMeta(**meta), spec=k8s.V1PodSpec(containers=containers, **spec))


@pytest.mark.parametrize(
    ("dag_id", "expected"),
    [
        ("cat_dev_load", "cat_dev"),
        ("dog_uat_a_b_c", "dog_uat"),
        ("cat_dev", None),  # no "<team_env>_" prefix
        ("fox_dev_load", None),  # not registered
        ("load", None),
        (None, None),
    ],
)
def test_team_env_of_dag_id(dag_id, expected):
    assert pol.team_env_of_dag_id(dag_id) == expected


def test_forces_team_service_account_and_labels():
    pod = _pod(service_account_name="airflow3-team-dog-uat", automount_service_account_token=True)
    pol.pod_mutation_hook(pod)
    assert pod.spec.service_account_name == "airflow3-team-cat-dev"
    assert pod.spec.automount_service_account_token is False
    assert pod.metadata.labels[pol.TEAM_LABEL] == "cat_dev"
    assert pod.metadata.labels[pol.EXECUTOR_LABEL] == "kubernetes"
    assert pod.metadata.labels[pol.WORKLOAD_IDENTITY_LABEL] == "true"
    assert pod.metadata.labels["component"] == "worker"  # existing labels kept


def test_team_from_label_when_no_annotation():
    pod = _pod("dog_uat_x", where="label")
    pol.pod_mutation_hook(pod)
    assert pod.spec.service_account_name == "airflow3-team-dog-uat"


def test_label_cannot_claim_another_team():
    # A pod_override cannot relabel itself into another team: the dag_id decides.
    pod = _pod("cat_dev_load")
    pod.metadata.labels[pol.TEAM_LABEL] = "dog_uat"
    pol.pod_mutation_hook(pod)
    assert pod.metadata.labels[pol.TEAM_LABEL] == "cat_dev"


def test_unknown_team_fails_closed():
    with pytest.raises(AirflowClusterPolicyViolation, match="team_env"):
        pol.pod_mutation_hook(_pod("fox_dev_load"))
    with pytest.raises(AirflowClusterPolicyViolation):
        pol.pod_mutation_hook(_pod(None))


def test_strips_host_access_and_privileges():
    host = k8s.V1Volume(name="host", host_path=k8s.V1HostPathVolumeSource(path="/"))
    scratch = k8s.V1Volume(name="scratch", empty_dir=k8s.V1EmptyDirVolumeSource())
    base = k8s.V1Container(
        name="base",
        volume_mounts=[
            k8s.V1VolumeMount(name="host", mount_path="/host"),
            k8s.V1VolumeMount(name="scratch", mount_path="/s"),
        ],
        security_context=k8s.V1SecurityContext(privileged=True, allow_privilege_escalation=True),
    )
    init = k8s.V1Container(name="init", volume_mounts=[k8s.V1VolumeMount(name="host", mount_path="/h")])
    pod = _pod(
        containers=[base],
        init_containers=[init],
        volumes=[host, scratch],
        host_network=True,
        host_pid=True,
        host_ipc=True,
    )
    pol.pod_mutation_hook(pod)
    assert [v.name for v in pod.spec.volumes] == ["scratch"]
    assert [m.name for m in pod.spec.containers[0].volume_mounts] == ["scratch"]
    assert pod.spec.init_containers[0].volume_mounts is None
    assert pod.spec.containers[0].security_context.privileged is False
    assert pod.spec.containers[0].security_context.allow_privilege_escalation is False
    assert pod.spec.init_containers[0].security_context.privileged is False
    assert (pod.spec.host_network, pod.spec.host_pid, pod.spec.host_ipc) == (False, False, False)


def test_pins_worker_pool():
    affinity = k8s.V1Affinity(
        node_affinity=k8s.V1NodeAffinity(
            required_during_scheduling_ignored_during_execution=k8s.V1NodeSelector(node_selector_terms=[])
        ),
        pod_anti_affinity=k8s.V1PodAntiAffinity(),
    )
    pod = _pod(
        node_selector={"airflow3.platform/pool": "platform"},
        tolerations=[
            k8s.V1Toleration(
                key="airflow3.platform/pool", operator="Equal", value="platform", effect="NoSchedule"
            )
        ],
        affinity=affinity,
    )
    pol.pod_mutation_hook(pod)
    assert pod.spec.node_selector == {"airflow3.platform/pool": "worker"}
    assert [(t.key, t.value) for t in pod.spec.tolerations] == [("airflow3.platform/pool", "worker")]
    assert pod.spec.affinity.node_affinity is None
    assert pod.spec.affinity.pod_anti_affinity is not None  # spreading preferences survive
