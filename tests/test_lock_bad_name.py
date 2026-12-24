import errno
import os

import pytest

from repo2graph.lock import BuildLock, LockUnavailableError


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENAMETOOLONG])
def test_a_rejected_lock_name_fails_at_once_not_as_a_timeout(tmp_path, monkeypatch, code):
    def refuse(self):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(BuildLock, "_open_lock_file", refuse)
    with pytest.raises(LockUnavailableError, match="cannot create build lock"):
        BuildLock(tmp_path / "out", timeout=0.2).acquire()
