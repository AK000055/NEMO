"""
core.development.execution_policy — Operation types and policy definitions.

DEV-1 defines the OperationType taxonomy and the ExecutionPolicy validation
interface.  No command execution, subprocess management, or BoundedRunner
functionality is implemented here — that belongs to DEV-2.

Policy versioning enables future fingerprint schema migrations without
invalidating stored DurableConfirmationStore records.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import FrozenSet, Optional


POLICY_VERSION: str = "ep1"   # bump on breaking policy changes


class OperationType(Enum):
    """
    Canonical taxonomy of development operations.

    Values are stable strings used in audit records and fingerprints.
    Do **not** rename or reorder existing members without also bumping
    ``POLICY_VERSION``.
    """

    # ── File operations ---------------------------------------------------
    FILE_READ        = "file_read"
    FILE_WRITE       = "file_write"
    FILE_DELETE      = "file_delete"
    FILE_RENAME      = "file_rename"
    DIRECTORY_CREATE = "directory_create"
    DIRECTORY_DELETE = "directory_delete"

    # ── Execution (DEV-2) — defined here for policy completeness ----------
    RUN_COMMAND = "run_command"
    RUN_TESTS   = "run_tests"

    # ── Version control (DEV-3) — defined here for policy completeness ---
    GIT_ADD    = "git_add"
    GIT_COMMIT = "git_commit"
    GIT_BRANCH = "git_branch"
    GIT_DIFF   = "git_diff"
    GIT_STATUS = "git_status"

    # ── Analysis (read-only) ----------------------------------------------
    CODE_READ    = "code_read"
    CODE_ANALYZE = "code_analyze"


# Operations that ALWAYS require operator confirmation
CONFIRMATION_REQUIRED_OPS: FrozenSet[OperationType] = frozenset({
    OperationType.FILE_DELETE,
    OperationType.FILE_WRITE,
    OperationType.DIRECTORY_DELETE,
    OperationType.RUN_COMMAND,
    OperationType.RUN_TESTS,
    OperationType.GIT_COMMIT,
    OperationType.GIT_BRANCH,
})

# Operations authorised in DEV-1 (file-system read/write; no execution, no git)
DEV1_PERMITTED_OPS: FrozenSet[OperationType] = frozenset({
    OperationType.FILE_READ,
    OperationType.FILE_WRITE,
    OperationType.DIRECTORY_CREATE,
    OperationType.CODE_READ,
    OperationType.CODE_ANALYZE,
})

# Operations that are destructive (require both confirmation AND WorkScope)
DESTRUCTIVE_OPS: FrozenSet[OperationType] = frozenset({
    OperationType.FILE_DELETE,
    OperationType.DIRECTORY_DELETE,
    OperationType.RUN_COMMAND,
    OperationType.GIT_COMMIT,
    OperationType.GIT_BRANCH,
})


@dataclass(frozen=True)
class ExecutionPolicy:
    """
    Policy governing which operations a WorkScope may authorise.

    An :class:`ExecutionPolicy` is associated with a :class:`~core.development
    .project_scope.ProjectScope` and constrains what any
    :class:`~core.development.work_scope.WorkScope` beneath it may grant.

    Attributes
    ----------
    policy_id : str
        Unique identifier for this policy instance.
    policy_version : str
        Schema version.  Included in operation fingerprints so that version
        changes invalidate previously computed fingerprints.
    permitted_operations : frozenset of OperationType
        Maximum set of operations any WorkScope under this policy may allow.
        ``WorkScope.permitted_operations`` must be a subset of this set.
    require_confirmation_for : frozenset of OperationType
        Operations that always require operator confirmation, regardless of
        WorkScope permissions.  Defaults to ``CONFIRMATION_REQUIRED_OPS``.
    allow_path_patterns : frozenset of str
        Maximum set of path glob patterns.  Empty = project root is the limit.
    description : str
        Human-readable policy description for audit displays.
    """

    policy_id:                str
    policy_version:           str                       = POLICY_VERSION
    permitted_operations:     FrozenSet[OperationType]  = field(
        default_factory=lambda: frozenset(DEV1_PERMITTED_OPS)
    )
    require_confirmation_for: FrozenSet[OperationType]  = field(
        default_factory=lambda: frozenset(CONFIRMATION_REQUIRED_OPS)
    )
    allow_path_patterns:      FrozenSet[str]            = field(default_factory=frozenset)
    description:              str                       = ""

    # ── Query helpers -----------------------------------------------------

    def allows(self, op: OperationType) -> bool:
        """Return ``True`` if the policy permits *op*."""
        return op in self.permitted_operations

    def requires_confirmation(self, op: OperationType) -> bool:
        """Return ``True`` if *op* always requires operator confirmation."""
        return op in self.require_confirmation_for

    def validate_work_scope_ops(
        self, work_scope_ops: "FrozenSet[OperationType]"
    ) -> None:
        """
        Raise :class:`ValueError` if *work_scope_ops* exceeds this policy.

        A WorkScope must never grant more than its parent policy allows.
        """
        excess = work_scope_ops - self.permitted_operations
        if excess:
            raise ValueError(
                f"WorkScope requests operations not permitted by policy "
                f"{self.policy_id!r}: {sorted(op.value for op in excess)}"
            )

    # ── Factory -----------------------------------------------------------

    @classmethod
    def dev1_default(cls, policy_id: Optional[str] = None) -> "ExecutionPolicy":
        """Return the default DEV-1 execution policy."""
        return cls(
            policy_id=policy_id or str(uuid.uuid4()),
            permitted_operations=frozenset(DEV1_PERMITTED_OPS),
            description=(
                "DEV-1 default policy: file read/write, directory create, "
                "code analysis.  No execution or git operations."
            ),
        )
