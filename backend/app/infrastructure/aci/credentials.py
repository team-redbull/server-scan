"""The ACI job's credentials, re-read while it runs (ADR-0073).

Kubernetes updates a mounted Secret's files inside a running pod, but never its environment
variables, so a user added to the Secret reaches a job that is already running.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import structlog

from app.infrastructure.aci.bcs_client import BcsClient, BcsConfigError, parse_accounts
from app.infrastructure.providers.redfish.targets import RedfishCredential

logger = structlog.get_logger(__name__)

BCS_ACCOUNTS = "INVENTORY_ACI_BCS_ACCOUNTS"
IDRAC_USERNAME = "INVENTORY_ACI_IDRAC_USERNAME"
IDRAC_PASSWORD = "INVENTORY_ACI_IDRAC_PASSWORD"  # noqa: S105 - a key name, not a password


class CredentialFiles:
    """One value per file, named like its variable: what a Secret volume mount gives."""

    def __init__(self, directory: str, fallback: Mapping[str, str]) -> None:
        """
        Remember where to read and what to use until a file says otherwise.

        Args:
            directory (str): The mounted directory, or "" to use only the fallback.
            fallback (Mapping[str, str]): Key -> value from the environment.
        """
        self._directory = Path(directory) if directory else None
        self._values = dict(fallback)

    def get(self, key: str) -> str:
        """
        The newest readable, non-empty value of one key.

        Args:
            key (str): The file and variable name.

        Returns:
            str: The file's value; the last good one when it is missing, unreadable or empty.
        """
        if self._directory is not None:
            try:
                # Exactly as stored, as an environment variable would be: no newline translation.
                value = (self._directory / key).read_bytes().decode()
            except (OSError, UnicodeError):
                value = ""
            if value.strip():
                self._values[key] = value
        return self._values.get(key, "")


class IdracCredentialSource:
    """The iDRAC login as it is now."""

    def __init__(self, files: CredentialFiles) -> None:
        """
        Read from these files.

        Args:
            files (CredentialFiles): The credential files.
        """
        self._files = files
        self._last: tuple[str, str] | None = None

    def __call__(self) -> RedfishCredential:
        """
        The current login, logging when it changed.

        Returns:
            RedfishCredential: The account for the next iDRAC read.
        """
        current = (self._files.get(IDRAC_USERNAME), self._files.get(IDRAC_PASSWORD))
        if self._last is not None and current != self._last:
            logger.info("aci.idrac_credential_reloaded", user=current[0])
        self._last = current
        return RedfishCredential(name="aci-idrac", username=current[0], password=current[1])


class BcsAccountsReloader:
    """Hands the BCS client its accounts again whenever the Secret changes."""

    def __init__(self, files: CredentialFiles, client: BcsClient, applied: str) -> None:
        """
        Watch the accounts the client was built from.

        Args:
            files (CredentialFiles): The credential files.
            client (BcsClient): The client to update.
            applied (str): The exact value the client was built from.
        """
        self._files = files
        self._client = client
        self._last = applied

    async def __call__(self) -> bool:
        """
        Apply a changed value; a malformed one keeps the current accounts.

        Returns:
            bool: Whether the client got new accounts.
        """
        raw = self._files.get(BCS_ACCOUNTS)
        if raw == self._last:
            return False
        self._last = raw
        try:
            accounts = parse_accounts(raw)
        except BcsConfigError as exc:
            logger.error(  # noqa: TRY400 - the message is the cause, and a traceback adds nothing
                "aci.bcs_accounts_reload_failed", error=str(exc), keeping="the current accounts"
            )
            return False
        await self._client.set_accounts(accounts)
        return True
