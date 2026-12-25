"""Shared fixtures for the Mistral Tutor test suite."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fakes import FakeKeyring  # noqa: E402
from mistral_tutor.config import Config  # noqa: E402


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "test.db")


@pytest.fixture
def fake_keyring():
    return FakeKeyring()


@pytest.fixture
def make_config(tmp_path, fake_keyring):
    """Factory for Config objects fully isolated from the real environment:
    fake keyring, empty environment, secrets file inside tmp_path."""

    def factory(values=None, keyring=None, environ=None, secrets_name="secrets.json"):
        return Config(
            values=values,
            keyring_backend=keyring if keyring is not None else fake_keyring,
            secrets_path=str(tmp_path / secrets_name),
            environ=environ if environ is not None else {},
        )

    return factory
