from __future__ import annotations

import pytest

from pulsestock.safety import assert_execution_disabled


def test_execution_boundary():
    assert_execution_disabled(False)
    with pytest.raises(RuntimeError):
        assert_execution_disabled(True)

