"""Tests for artifact integrity, output path hardening, BuildLock, and transactional staging.

Issues covered: #268 (artifact integrity model), #269 (output path hardening),
#300 (transactional builds), #301 (cross-platform locking).

Per CONTRIBUTING.md: assertions use hand-derived literal values, never values recomputed
by the code under test.
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest
from conftest import write_simple_repo

from repo2graph.cli import main
from repo2graph.export import path as artifact_path

# ============================================================================
# helpers
# ============================================================================


def build_index(repo: Path, out: Path, extra_args=()) -> int:
    return main(["build", str(repo), "-o", str(out), "--formats", "jsonl", *extra_args])


# ============================================================================
# validate_outdir — path hardening
# ============================================================================


class TestValidateOutdir:
    def test_ok_for_normal_subdir(self, tmp_path):
        from repo2graph.integrity import validate_outdir

        result = validate_outdir(tmp_path / "index")
        assert result == (tmp_path / "index").resolve()

    def test_ok_for_an_existing_index_dir(self, tmp_path):
        """The nodes file in `agent/` is what marks a directory as ours to reuse.

        That, and not the directory's name, is the recognition signal -- the
        contrast is `test_rejects_foreign_dir` below, which is the same call
        against a directory holding an unrelated file. A duplicate of this test
        asserted the same thing under the name
        `test_allows_dir_with_r2g_marker`, differing only in calling the
        directory `idx` instead of `.r2g`; `validate_outdir` never looks at the
        name, so it was the same case twice.
        """
        from repo2graph.integrity import validate_outdir

        idx = tmp_path / ".r2g"
        idx.mkdir()
        (idx / "agent").mkdir()
        (idx / "agent" / "nodes.jsonl").touch()
        result = validate_outdir(idx)
        assert result == idx.resolve()

    def test_rejects_filesystem_root(self):
        from repo2graph.integrity import validate_outdir

        if sys.platform == "win32":
            root = Path("C:\\")
        else:
            root = Path("/")
        with pytest.raises(ValueError, match="Refusing"):
            validate_outdir(root)

    def test_rejects_repo_root(self, tmp_path):
        from repo2graph.integrity import validate_outdir

        repo = tmp_path / "repo"
        repo.mkdir()
        with pytest.raises(ValueError, match="Refusing to use repository root"):
            validate_outdir(repo, repo_root=repo)

    def test_rejects_the_git_dir_even_with_force(self, tmp_path):
        from repo2graph.integrity import validate_outdir

        repo = tmp_path / "repo"
        (repo / ".git" / "objects").mkdir(parents=True)
        main_git = tmp_path / "main" / ".git" / "worktrees" / "wt"  # another checkout's gitdir
        for out in (repo / ".git", repo / ".git" / "objects", main_git):
            with pytest.raises(ValueError, match=r"\.git"):
                validate_outdir(out, repo_root=repo, force=True)

    def test_rejects_existing_file(self, tmp_path):
        from repo2graph.integrity import validate_outdir

        f = tmp_path / "myfile.txt"
        f.write_text("data", encoding="utf8")
        with pytest.raises(ValueError, match="not a directory"):
            validate_outdir(f)

    @pytest.mark.skipif(
        sys.platform == "win32", reason="symlinks require elevated rights on Windows"
    )
    def test_rejects_symlink_by_default(self, tmp_path):
        from repo2graph.integrity import validate_outdir

        target = tmp_path / "real_dir"
        target.mkdir()
        link = tmp_path / "link"
        link.symlink_to(target)
        with pytest.raises(ValueError, match="symlink"):
            validate_outdir(link)

    @pytest.mark.skipif(
        sys.platform == "win32", reason="symlinks require elevated rights on Windows"
    )
    def test_allows_symlink_when_flag_set(self, tmp_path):
        from repo2graph.integrity import validate_outdir

        target = tmp_path / "real_dir"
        target.mkdir()
        link = tmp_path / "link"
        link.symlink_to(target)
        result = validate_outdir(link, allow_symlink=True)
        assert result is not None

    def test_rejects_foreign_non_empty_dir_without_force(self, tmp_path):
        from repo2graph.integrity import validate_outdir

        foreign = tmp_path / "foreign"
        foreign.mkdir()
        (foreign / "some_file.txt").write_text("unrelated content", encoding="utf8")
        with pytest.raises(ValueError, match="--force"):
            validate_outdir(foreign)

    def test_allows_foreign_dir_with_force(self, tmp_path):
        from repo2graph.integrity import validate_outdir

        foreign = tmp_path / "foreign"
        foreign.mkdir()
        (foreign / "some_file.txt").write_text("unrelated content", encoding="utf8")
        result = validate_outdir(foreign, force=True)
        assert result == foreign.resolve()


# ============================================================================
# BuildLock — mutual exclusion and timeout
# ============================================================================


class TestBuildLock:
    def test_acquire_and_release(self, tmp_path):
        from repo2graph.lock import BuildLock

        lock = BuildLock(tmp_path / "idx")
        lock.acquire()
        assert lock._acquired
        lock.release()
        assert not lock._acquired

    def test_context_manager_holds_the_lock_then_releases_it(self, tmp_path):
        """The lock file exists for the duration of the block and not after.

        The previous assertion was `lock_file.exists() or True`, which is True
        whatever the lock does. The file is a *sibling* of the target, not a
        child -- `.idx.r2glock` next to `idx/` -- which is what that dead
        assertion was reaching for.
        """
        from repo2graph.lock import BuildLock

        lock_file = tmp_path / ".idx.r2glock"
        assert not lock_file.exists()
        with BuildLock(tmp_path / "idx") as lock:
            assert lock_file.exists(), sorted(p.name for p in tmp_path.iterdir())
            assert lock._acquired
        assert not lock_file.exists(), "the lock file outlived the block"
        assert not lock._acquired

    def test_lock_metadata_written(self, tmp_path):
        from repo2graph.lock import BuildLock

        idx = tmp_path / "idx"
        lock = BuildLock(idx)
        lock.acquire()
        lock_file = lock.lock_file
        assert lock_file.exists()

        # On Windows, msvcrt.locking prevents external reads of the locked file.
        # Read via the internal file handle instead.
        fh = lock._fh
        assert fh is not None
        fh.seek(0)
        meta = json.loads(fh.read())
        lock.release()

        assert meta["pid"] == os.getpid()
        assert "host" in meta
        assert "created_at" in meta

    def test_the_command_line_stays_out_of_the_lock_file(self, tmp_path, monkeypatch):
        """`github --token X` put the token on disk, and a killed build left it there."""
        from repo2graph.lock import BuildLock

        fake = "Zq7" * 12
        monkeypatch.setattr(sys, "argv", ["repo2graph", "github", "o/r", "--token", fake])
        lock = BuildLock(tmp_path / "idx")
        lock.acquire()
        lock._fh.seek(0)
        written = lock._fh.read()
        lock.release()
        assert str(os.getpid()) in written and fake not in written

        # A lock an older version holds still has it: the timeout message must not repeat it.
        lock.lock_file.write_text(json.dumps({"pid": 1, "command": ["--token", fake]}))
        assert lock._read_holder_metadata() == {"pid": 1}

    def test_timeout_when_already_held(self, tmp_path):
        """A second lock acquire on the same outdir must time out cleanly."""
        from repo2graph.lock import BuildLock, LockTimeoutError

        idx = tmp_path / "idx"
        first = BuildLock(idx, timeout=60.0)
        first.acquire()
        try:
            second = BuildLock(idx, timeout=0.2)  # very short timeout
            with pytest.raises(LockTimeoutError):
                second.acquire()
        finally:
            first.release()

    def test_a_read_only_parent_fails_fast_instead_of_waiting_out_the_timeout(self, tmp_path):
        """EROFS cannot clear by itself, so retrying for the whole timeout and
        then blaming a holder that does not exist sends the user elsewhere."""
        import errno

        from repo2graph.lock import BuildLock, LockUnavailableError

        lock = BuildLock(tmp_path / "idx", timeout=30.0)

        def refuse(*a, **k):
            raise OSError(errno.EROFS, "Read-only file system")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("builtins.open", refuse)
            started = time.monotonic()
            with pytest.raises(LockUnavailableError, match="read-only"):
                lock.acquire()
        # Fast-fail, not the 30s timeout.
        assert time.monotonic() - started < 5.0

    @pytest.mark.skipif(sys.platform != "win32", reason="EACCES is transient only on Windows")
    def test_a_windows_sharing_violation_is_retried_not_treated_as_unwritable(self, tmp_path):
        """OneDrive, antivirus and the search indexer briefly hold a new index's
        files open; NTFS answers EACCES until they let go, and it clears.

        `export._rename` already retries exactly that. This lock used to retry
        every OSError too, then started fast-failing on EACCES -- turning a
        self-clearing hiccup into a build failure that blamed a read-only
        parent. The third attempt here succeeds, so acquire() must as well.
        """
        import errno

        from repo2graph.lock import BuildLock

        real_open = open
        attempts = []

        def flaky(*a, **k):
            attempts.append(1)
            if len(attempts) <= 2:
                raise PermissionError(errno.EACCES, "Permission denied")
            return real_open(*a, **k)

        lock = BuildLock(tmp_path / "idx", timeout=30.0)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("builtins.open", flaky)
            lock.acquire()
        try:
            assert lock._acquired
            assert len(attempts) == 3
        finally:
            lock.release()

    def test_stale_lock_is_reclaimed(self, tmp_path):
        """A lock file from a non-existent PID is reclaimed on next acquire."""
        from repo2graph.lock import BuildLock

        idx = tmp_path / "idx"
        lock = BuildLock(idx)
        # Write a lock file with a fake (certainly dead) PID
        lock.lock_file.parent.mkdir(parents=True, exist_ok=True)
        lock.lock_file.write_text(
            json.dumps({"pid": 99999999, "host": "localhost", "created_at": 0.0}),
            encoding="utf8",
        )
        # A fresh lock should reclaim it and acquire successfully
        fresh = BuildLock(idx, timeout=2.0)
        fresh.acquire()
        assert fresh._acquired
        fresh.release()

    def test_is_pid_alive_paths(self, monkeypatch):
        from repo2graph.lock import _is_pid_alive

        assert not _is_pid_alive(-1)
        assert not _is_pid_alive(0)
        assert _is_pid_alive(os.getpid())
        assert not _is_pid_alive(99999999)

        # Test Unix path
        monkeypatch.setattr("sys.platform", "linux")

        def fake_kill(pid, sig):
            if pid == 100:
                raise ProcessLookupError()
            elif pid == 200:
                raise PermissionError()
            elif pid == 300:
                raise OSError()
            return None

        monkeypatch.setattr("os.kill", fake_kill)
        assert not _is_pid_alive(100)
        assert _is_pid_alive(200)
        assert not _is_pid_alive(300)
        assert _is_pid_alive(400)

    def test_release_when_not_acquired(self, tmp_path):
        from repo2graph.lock import BuildLock

        lock = BuildLock(tmp_path / "idx")
        # Should be a no-op
        lock.release()
        assert not lock._acquired

    def test_stale_lock_threshold_reclaimed(self, tmp_path):
        import time

        from repo2graph.lock import BuildLock

        idx = tmp_path / "idx"
        lock = BuildLock(idx, stale_threshold=1.0)
        lock.lock_file.parent.mkdir(parents=True, exist_ok=True)
        lock.lock_file.write_text("{}", encoding="utf8")
        past = time.time() - 100.0
        os.utime(lock.lock_file, (past, past))

        fresh = BuildLock(idx, stale_threshold=1.0, timeout=2.0)
        fresh.acquire()
        assert fresh._acquired
        fresh.release()

    def test_read_holder_metadata_edge_cases(self, tmp_path):
        from repo2graph.lock import BuildLock

        idx = tmp_path / "idx"
        lock = BuildLock(idx)
        meta = lock._read_holder_metadata()
        assert meta["file"] == str(lock.lock_file)

        lock.lock_file.write_text("invalid json", encoding="utf8")
        meta2 = lock._read_holder_metadata()
        assert meta2["file"] == str(lock.lock_file)
        lock.lock_file.unlink()

    # Replaces test_try_reclaim_stale_unlink_error, which covered a branch of
    # the age-based reclaim. That reclaim unlinked the lock file of a holder
    # that was merely slow, which displaced it and let a second builder run
    # dump_all's directory swap over the same index concurrently. The OS lock
    # is now the only authority, so there is no reclaim left to cover; these
    # pin what replaced it.

    def test_an_aged_lock_is_not_stolen_from_a_live_holder(self, tmp_path):
        """A build slower than the stale threshold keeps its lock.

        `_write_metadata` runs once, at acquire, so mtime measures how long
        the holder has been working -- not whether it is stuck. Reclaiming on
        that alone meant any build over the threshold was joined by a second.
        """
        import time

        from repo2graph.lock import BuildLock, LockTimeoutError

        idx = tmp_path / "idx"
        holder = BuildLock(idx, stale_threshold=1.0)
        holder.acquire()
        try:
            past = time.time() - 10_000.0
            os.utime(holder.lock_file, (past, past))

            second = BuildLock(idx, stale_threshold=1.0, timeout=0.5)
            with pytest.raises(LockTimeoutError) as exc:
                second.acquire()
            assert not second._acquired
            # The age becomes a diagnostic rather than a licence to take over.
            assert "held for" in str(exc.value)
        finally:
            holder.release()

    def test_an_unreadable_holder_is_unknown_not_on_another_host(self, tmp_path):
        """Windows locks the byte a reader needs, so a held lock's details cannot be read."""
        import time

        from repo2graph.lock import BuildLock, LockTimeoutError

        idx = tmp_path / "idx"
        holder = BuildLock(idx)
        holder.acquire()
        try:
            past = time.time() - 10_000.0
            os.utime(holder.lock_file, (past, past))

            def waited(**meta):
                second = BuildLock(idx, stale_threshold=1.0, timeout=0.3)
                if meta:
                    second._read_holder_metadata = lambda: meta
                with pytest.raises(LockTimeoutError) as exc:
                    second.acquire()
                return str(exc.value)

            # What Windows gives while the lock is held; POSIX can read the holder.
            unread = waited(file=str(holder.lock_file))
            assert "held by: an unknown process" in unread and "holder is unknown" in unread
            assert "another host" not in unread
            assert "on another host" in waited(pid=os.getpid(), host="elsewhere.example")
            if sys.platform == "win32":
                assert "another host" not in waited()
        finally:
            holder.release()

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Windows refuses to unlink an open file, which is why this race is POSIX-only",
    )
    def test_releasing_does_not_unlink_a_lock_file_that_is_not_ours(self, tmp_path):
        """release() must not delete whatever happens to sit at the path.

        If the name was replaced while we held our file, the thing at the path
        is another holder's live lock; removing it would admit a third builder.
        """
        from repo2graph.lock import BuildLock

        idx = tmp_path / "idx"
        mine = BuildLock(idx)
        mine.acquire()

        # Stand in for "someone replaced the name": point the lock path at a
        # different file than the descriptor we hold.
        impostor = mine.lock_file.parent / "impostor"
        impostor.write_text("another holder", encoding="utf8")
        mine.lock_file.unlink()
        impostor.rename(mine.lock_file)

        mine.release()

        assert mine.lock_file.exists(), "release() deleted a lock file it did not own"
        assert mine.lock_file.read_text(encoding="utf8") == "another holder"

    def test_unix_os_lock_and_release(self, tmp_path, monkeypatch):
        import types

        from repo2graph.lock import BuildLock

        monkeypatch.setattr("sys.platform", "linux")
        mock_fcntl = types.ModuleType("fcntl")
        mock_fcntl.LOCK_EX = 2  # type: ignore
        mock_fcntl.LOCK_NB = 4  # type: ignore
        mock_fcntl.LOCK_UN = 8  # type: ignore

        def fake_flock(fd, op):
            pass

        mock_fcntl.flock = fake_flock  # type: ignore
        monkeypatch.setitem(sys.modules, "fcntl", mock_fcntl)

        lock = BuildLock(tmp_path / "idx")
        lock.lock_file.parent.mkdir(parents=True, exist_ok=True)
        with open(lock.lock_file, "w") as fh:
            assert lock._try_os_lock(fh)
            lock._release_os_lock(fh)

            def error_flock(fd, op):
                raise OSError("error")

            mock_fcntl.flock = error_flock  # type: ignore
            assert not lock._try_os_lock(fh)
            lock._release_os_lock(fh)


# ============================================================================
# verify_artifacts — integrity report
# ============================================================================


class TestVerifyArtifacts:
    def test_valid_index_reports_valid(self, tmp_path):
        from repo2graph.integrity import verify_artifacts

        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        main(["build", str(repo), "-o", str(out)])

        report = verify_artifacts(out)
        assert report.status == "valid"
        assert report.is_valid
        assert not report.errors
        # build_id should be populated (new manifest format)
        assert report.build_id is not None
        assert len(report.build_id) == 36  # UUID4 length

    def test_missing_dir_reports_partial(self, tmp_path):
        from repo2graph.integrity import verify_artifacts

        report = verify_artifacts(tmp_path / "nonexistent")
        assert report.status == "partial"
        assert any("does not exist" in e for e in report.errors)

    def test_corrupt_manifest_reports_corrupt(self, tmp_path):
        from repo2graph.integrity import verify_artifacts

        out = tmp_path / "idx"
        (out / "agent").mkdir(parents=True)
        (out / "agent" / "manifest.json").write_text("NOT_JSON{{{", encoding="utf8")

        report = verify_artifacts(out)
        assert report.status == "corrupt"
        assert any("manifest" in e.lower() for e in report.errors)

    def test_checksum_mismatch_reports_corrupt(self, tmp_path):
        from repo2graph.integrity import verify_artifacts

        # Build a valid index first
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        main(["build", str(repo), "-o", str(out)])

        # Tamper with nodes.jsonl
        nodes_path = artifact_path(out, "nodes.jsonl")
        nodes_path.write_text(
            '{"id": "TAMPERED", "type": "file", "path": "tampered.py"}\n', encoding="utf8"
        )

        report = verify_artifacts(out)
        # The checksum for nodes.jsonl in manifest no longer matches the file
        assert report.status in ("corrupt",)
        assert any("mismatch" in e.lower() or "Checksum" in e for e in report.errors)

    def test_map_refreshes_graph_html_checksum(self, tmp_path):
        from repo2graph.integrity import compute_file_checksum, verify_artifacts

        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        main(["build", str(repo), "-o", str(out)])

        manifest_path = artifact_path(out, "manifest.json")
        old_manifest = json.loads(manifest_path.read_text(encoding="utf8"))
        old_checksum = old_manifest["checksums"]["human/graph.html"]

        main(["map", "-o", str(out), "--viz-nodes", "0"])

        new_checksum = compute_file_checksum(artifact_path(out, "graph.html"))
        new_manifest = json.loads(manifest_path.read_text(encoding="utf8"))
        assert new_checksum != old_checksum
        assert new_manifest["checksums"]["human/graph.html"] == new_checksum
        assert verify_artifacts(out).status == "valid"

    def test_missing_critical_file_reports_partial(self, tmp_path):
        from repo2graph.integrity import verify_artifacts

        # Build a valid index
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        main(["build", str(repo), "-o", str(out)])

        # Remove a critical file
        artifact_path(out, "chunks.jsonl").unlink()

        report = verify_artifacts(out)
        assert report.status in ("partial", "corrupt")
        assert any("chunks.jsonl" in e for e in report.errors)

    def test_corrupt_chunks_jsonl_reports_corrupt(self, tmp_path):
        from repo2graph.integrity import verify_artifacts

        out = tmp_path / "idx"
        (out / "agent").mkdir(parents=True)
        (out / "agent" / "manifest.json").write_text(
            '{"format": "repo2graph/1", "repo": "test"}', encoding="utf8"
        )
        (out / "agent" / "chunks.jsonl").write_text(
            '{"id": "c1", "text": "valid"}\nNOT_VALID_JSON\n', encoding="utf8"
        )

        report = verify_artifacts(out)
        assert report.status == "corrupt"
        assert any("chunks.jsonl" in e for e in report.errors)

    def test_vector_build_id_mismatch_reports_stale(self, tmp_path):
        from repo2graph.integrity import verify_artifacts

        # Build a valid index
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        main(["build", str(repo), "-o", str(out)])

        # Plant a fake vectors.meta.json with a different build_id
        manifest_data = json.loads(artifact_path(out, "manifest.json").read_text(encoding="utf8"))
        _ = manifest_data.get("build_id", "real-id")

        fake_meta = {
            "format": "repo2graph/vectors-1",
            "model_id": "test/model",
            "dim": 8,
            "count": 0,
            "chunk_ids": [],
            "text_hashes": [],
            "build_id": "00000000-0000-0000-0000-000000000000",  # differs from real
        }
        agent_dir = out / "agent"
        # Also need a fake vectors.npy (minimal valid NPY header)
        import struct

        magic = b"\x93NUMPY"
        header_body = "{'descr': '<f4', 'fortran_order': False, 'shape': (0, 8), }}"
        pad = -(len(magic) + 4 + len(header_body) + 1) % 64
        header_body += " " * pad + "\n"
        header_len = struct.pack("<H", len(header_body))
        npy_bytes = magic + bytes([1, 0]) + header_len + header_body.encode("latin1")
        (agent_dir / "vectors.npy").write_bytes(npy_bytes)
        (agent_dir / "vectors.meta.json").write_text(
            json.dumps(fake_meta, indent=2), encoding="utf8"
        )

        report = verify_artifacts(out)
        # build_id mismatch → stale
        assert report.status in ("stale",)
        assert any("build_id" in w or "differs" in w for w in report.warnings)

    # GHSA-6wrx-c2rg-mvm9. The manifest is untrusted input: this project ships
    # indexes on a `graph` branch, as Action artifacts and in examples/, and
    # `doctor` on a received index is the documented way to check one. That is
    # exactly when a checksum key becomes attacker-chosen.

    @staticmethod
    def _index_naming(tmp_path, key):
        """An index whose manifest declares one checksum, for `key`."""
        idx = tmp_path / "idx"
        (idx / "agent").mkdir(parents=True)
        for name in ("nodes.jsonl", "edges.jsonl", "chunks.jsonl"):
            (idx / "agent" / name).write_text("", encoding="utf8")
        (idx / "agent" / "manifest.json").write_text(
            json.dumps(
                {"format": "repo2graph/1", "checksums": {key: "sha256:" + "0" * 64}},
            ),
            encoding="utf8",
        )
        return idx

    @pytest.mark.parametrize("shape", ["absolute", "dotdot"])
    def test_manifest_cannot_name_a_path_outside_the_index(self, tmp_path, shape):
        """An absolute or escaping key must be refused before anything is read.

        `out / rel_path` discards `out` when rel_path is absolute, so the loop
        used to hash any file the process could reach and put the real digest
        in `errors` -- a hash-disclosure oracle -- while a missing file
        reported differently from a mismatching one, probing for existence.
        """
        from repo2graph.integrity import verify_artifacts

        secret = tmp_path / "outside_the_index.txt"
        # write_bytes, not write_text: text mode translates "\n" to "\r\n" on
        # Windows, which would change the file's digest and make the literal
        # pinned below vacuous on exactly the platform this repo's CI adds a
        # leg for.
        secret.write_bytes(b"SUPER SECRET CONTENT\n")
        key = str(secret.resolve()) if shape == "absolute" else "../outside_the_index.txt"
        idx = self._index_naming(tmp_path, key)

        report = verify_artifacts(idx)

        assert report.status == "corrupt"
        assert report.checked_files == 0, "the outside file was read"
        assert any("outside the index" in e for e in report.errors), report.errors
        # sha256 of b"SUPER SECRET CONTENT\n", pinned as a literal. The digest
        # must appear nowhere, as a mismatch or a "cannot read" message alike.
        digest = "86e4ec134d254afcc457f8ca82c501eebb296f9a6449c1ab2cc87e4f5814dea3"
        joined = " ".join(report.errors)
        assert digest not in joined
        assert "SUPER SECRET" not in joined

    def test_a_relative_manifest_key_is_still_checked(self, tmp_path):
        """The guard must reject escapes only -- an ordinary key still verifies.

        Without this, a containment check that rejected everything would look
        exactly as green as one that works.
        """
        from repo2graph.integrity import verify_artifacts

        idx = self._index_naming(tmp_path, "agent/nodes.jsonl")

        report = verify_artifacts(idx)

        assert report.checked_files == 1
        assert report.status == "corrupt"  # the planted hash is deliberately wrong
        assert any("Checksum mismatch for agent/nodes.jsonl" in e for e in report.errors)


# ============================================================================
# Transactional staging — dump_all atomic swap
# ============================================================================


class TestTransactionalBuild:
    def test_successful_build_produces_index_in_outdir(self, tmp_path):
        """A normal build leaves artifacts in outdir, no staging dir leftover."""
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        rc = build_index(repo, out)
        assert rc == 0
        assert artifact_path(out, "manifest.json").exists()
        assert artifact_path(out, "nodes.jsonl").exists()

        # No staging leftovers
        staging_dirs = list(tmp_path.glob(".idx.staging.*"))
        assert staging_dirs == [], staging_dirs

    def test_rebuild_preserves_vectors(self, tmp_path):
        """After a rebuild, vectors.npy planted by an earlier embed must survive."""
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        build_index(repo, out)

        # Plant a fake vectors file (we don't need a real embedder)
        agent_dir = out / "agent"
        (agent_dir / "vectors.npy").write_bytes(b"\x93NUMPY fake")
        (agent_dir / "vectors.meta.json").write_text(
            '{"format": "repo2graph/vectors-1", "model_id": "x", "dim": 2, "count": 0, "chunk_ids": [], "text_hashes": []}',
            encoding="utf8",
        )

        # Rebuild (no embed)
        build_index(repo, out)

        # vectors.npy must still be present (copied from old outdir to staging)
        assert (agent_dir / "vectors.npy").exists()
        assert (agent_dir / "vectors.npy").read_bytes() == b"\x93NUMPY fake"

    def test_second_build_updates_manifest_build_id(self, tmp_path):
        """Each build writes a fresh build_id; successive builds produce different IDs."""
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        build_index(repo, out)
        build_id_1 = json.loads(artifact_path(out, "manifest.json").read_text(encoding="utf8"))[
            "build_id"
        ]

        build_index(repo, out)
        build_id_2 = json.loads(artifact_path(out, "manifest.json").read_text(encoding="utf8"))[
            "build_id"
        ]

        assert build_id_1 != build_id_2

    def test_manifest_has_checksums(self, tmp_path):
        """manifest.json must carry a non-empty checksums dict after a full build."""
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        build_index(repo, out)
        manifest = json.loads(artifact_path(out, "manifest.json").read_text(encoding="utf8"))

        checksums = manifest.get("checksums")
        assert isinstance(checksums, dict)
        assert len(checksums) > 0
        # Every checksum must be sha256:<hex>
        for rel, ck in checksums.items():
            assert ck.startswith("sha256:"), (rel, ck)
            assert len(ck) == len("sha256:") + 64, (rel, ck)

    def test_manifest_has_provenance_fields(self, tmp_path):
        """manifest.json must carry build_id, tool_version, schema_version, created_at."""
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        build_index(repo, out)
        manifest = json.loads(artifact_path(out, "manifest.json").read_text(encoding="utf8"))

        assert "build_id" in manifest
        assert "tool_version" in manifest
        assert manifest.get("schema_version") == 1
        assert "created_at" in manifest
        # build_id must be a valid UUID4
        import uuid

        uid = uuid.UUID(manifest["build_id"])
        assert uid.version == 4


# ============================================================================
# CLI integration — --allow-symlink-out, --force, --lock-timeout
# ============================================================================


class TestCLIFlags:
    def test_force_flag_allows_foreign_dir(self, tmp_path):
        """--force lets build write into a non-r2g directory."""
        repo = write_simple_repo(tmp_path)
        foreign = tmp_path / "foreign"
        foreign.mkdir()
        (foreign / "unrelated.txt").write_text("data", encoding="utf8")

        rc = build_index(repo, foreign, extra_args=("--force",))
        assert rc == 0
        assert (foreign / "agent" / "manifest.json").exists()

    def test_build_refuses_repo_root_as_outdir(self, tmp_path):
        """build must raise SystemExit when -o points at the repo itself."""
        repo = write_simple_repo(tmp_path)
        with pytest.raises(SystemExit):
            main(["build", str(repo), "-o", str(repo), "--formats", "jsonl"])

    def test_lock_timeout_flag_is_accepted(self, tmp_path):
        """--lock-timeout is parsed without error (value consumed by cmd_build)."""
        repo = write_simple_repo(tmp_path)
        out = tmp_path / "idx"
        rc = main(
            ["build", str(repo), "-o", str(out), "--formats", "jsonl", "--lock-timeout", "30"]
        )
        assert rc == 0


# ============================================================================
# run_git — safe git command execution
# ============================================================================


class TestRunGit:
    def test_run_git_success(self):
        from repo2graph.integrity import run_git

        repo_root = Path(__file__).resolve().parents[1]
        out = run_git(repo_root, ["rev-parse", "--is-inside-work-tree"])
        assert out == "true"

    def test_run_git_non_git_dir_returns_none(self, tmp_path):
        from repo2graph.integrity import run_git

        non_repo = tmp_path / "not_a_repo"
        non_repo.mkdir()
        out = run_git(non_repo, ["status"])
        assert out is None

    def test_run_git_invalid_command_returns_none(self):
        from repo2graph.integrity import run_git

        repo_root = Path(__file__).resolve().parents[1]
        out = run_git(repo_root, ["non-existent-subcommand-12345"])
        assert out is None


@pytest.mark.skipif(sys.platform == "win32", reason="fsmonitor hook is a shell command")
def test_untrusted_checkout_fsmonitor_does_not_run_during_build(tmp_path):
    """#455: `ls-files`/`check-ignore` read the index, which runs the
    repository's own `core.fsmonitor` unless the invocation overrides it."""
    import shutil
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("git not available")
    from repo2graph.discovery import _count_gitignored, _git_files, explain_path

    repo = write_simple_repo(tmp_path)
    git = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True, stdin=subprocess.DEVNULL)
    subprocess.run([*git, "add", "-A"], check=True, stdin=subprocess.DEVNULL)
    subprocess.run([*git, "commit", "-qm", "i"], check=True, stdin=subprocess.DEVNULL)
    marker = tmp_path / "PWNED"
    subprocess.run(
        [*git, "config", "core.fsmonitor", f"touch '{marker}'; false #"],
        check=True,
        stdin=subprocess.DEVNULL,
    )

    assert _git_files(repo)
    _count_gitignored(repo)
    explain_path(repo, next(p for p in repo.rglob("*.py")))
    assert not marker.exists(), "the checkout's core.fsmonitor ran"


def test_unwritable_lock_dir_fails_fast_with_the_real_cause(tmp_path, monkeypatch):
    """#451 D9: a read-only mount used to wait the full timeout and then blame
    a lock holder that did not exist."""
    import builtins
    import errno
    import time

    from repo2graph.lock import BuildLock, LockTimeoutError

    real_open = builtins.open

    def ro_open(path, *a, **kw):
        if str(path).endswith(".r2glock"):
            raise OSError(errno.EROFS, "Read-only file system")
        return real_open(path, *a, **kw)

    monkeypatch.setattr(builtins, "open", ro_open)
    t0 = time.monotonic()
    with pytest.raises(LockTimeoutError, match="Read-only file system"):
        BuildLock(tmp_path / "out", timeout=30).acquire()
    assert time.monotonic() - t0 < 5


def test_leftover_staging_and_backup_dirs_are_not_indexed(tmp_path):
    """#451 D7: a crash mid-swap leaves `.<out>.staging.*`/`.<out>.backup.*`
    holding a whole index; discovery must never treat it as source."""
    from repo2graph.graph import build

    (tmp_path / "app.py").write_text("def f():\n    return 1\n", encoding="utf8")
    for leftover in (".r2g.staging.123.deadbeef", ".r2g.backup.456", "r2g.backup.7x"):
        d = tmp_path / leftover
        d.mkdir()
        (d / "leak.py").write_text("def leaked():\n    pass\n", encoding="utf8")
    g = build(tmp_path, jobs=1)
    paths = {n.get("path") for n in g.nodes.values()}
    assert "app.py" in paths
    assert not any(p and "leak.py" in p and ".r2g." in p for p in paths), paths
    assert "r2g.backup.7x/leak.py" in paths  # a normal directory is still source


def test_index_files_and_swap_are_fsynced(tmp_path, monkeypatch):
    """#451 D5: an unflushed write survives a crash as an empty file that every
    "index exists" check accepts. Files and the swapped directories are synced."""
    from repo2graph import export
    from repo2graph.graph import build

    synced = []
    real = os.fsync
    monkeypatch.setattr(export.os, "fsync", lambda fd: synced.append(fd) or real(fd))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("def f():\n    pass\n", encoding="utf8")
    g = build(tmp_path / "src", jobs=1)
    from repo2graph.chunks import iter_chunks

    export.dump_all(g, iter_chunks(g), tmp_path / "out", {"jsonl"})
    assert len(synced) >= 5


def test_ignored_directory_is_counted_once_not_walked(tmp_path):
    """#456 P6: without --directory, git enumerated every file under an ignored
    node_modules/venv on each build just to produce a count."""
    import shutil
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("git not available")
    from repo2graph.discovery import _count_gitignored

    (tmp_path / ".gitignore").write_text("node_modules/\n", encoding="utf8")
    nm = tmp_path / "node_modules" / "pkg"
    nm.mkdir(parents=True)
    for i in range(50):
        (nm / f"f{i}.js").write_text("x\n", encoding="utf8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, stdin=subprocess.DEVNULL)
    assert _count_gitignored(tmp_path) == 1


def test_windows_junction_counts_as_a_link(tmp_path, monkeypatch):
    """#451 D6: `is_symlink()` is False for an NTFS junction, so the output-path
    guard could be walked around with `mklink /J`."""
    from types import SimpleNamespace

    from repo2graph import integrity

    d = tmp_path / "out"
    d.mkdir()
    monkeypatch.setattr(integrity, "_WINDOWS", True)
    monkeypatch.setattr(
        type(d), "lstat", lambda self: SimpleNamespace(st_file_attributes=0x400, st_mode=0o40755)
    )
    assert integrity._is_link_like(d)
    with pytest.raises(ValueError, match="symlink"):
        integrity.validate_outdir(d)


def test_swap_rename_retries_a_transient_windows_sharing_violation(tmp_path, monkeypatch):
    """#451 D4: OneDrive or an AV scanner holding a file open made the swap fail
    hard with WinError 32, though the lock clears within a second."""
    from pathlib import Path as _P

    from repo2graph import export

    monkeypatch.setattr(export, "_WINDOWS", True)
    monkeypatch.setattr(export.time, "sleep", lambda s: None)
    real = _P.rename
    fails = {"n": 2}

    def flaky(self, dst):
        if fails["n"]:
            fails["n"] -= 1
            raise PermissionError(32, "The process cannot access the file")
        return real(self, dst)

    monkeypatch.setattr(_P, "rename", flaky)
    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    export._rename(src, dst)
    assert dst.is_dir() and not src.exists()


def test_swap_rename_does_not_retry_off_windows(tmp_path, monkeypatch):
    from pathlib import Path as _P

    from repo2graph import export

    monkeypatch.setattr(export, "_WINDOWS", False)
    calls = []

    def denied(self, dst):
        calls.append(dst)
        raise PermissionError(13, "denied")

    monkeypatch.setattr(_P, "rename", denied)
    with pytest.raises(PermissionError):
        export._rename(tmp_path / "a", tmp_path / "b")
    assert len(calls) == 1


def test_git_discovery_failure_in_a_checkout_is_announced(tmp_path, monkeypatch, capsys):
    """#453 S13: the walk fallback ignores .gitignore; when git fails inside a
    real checkout the file set silently changed."""
    from repo2graph import discovery as discovery_mod
    from repo2graph.graph import build

    (tmp_path / ".git").mkdir()
    (tmp_path / "a.py").write_text("def f():\n    pass\n", encoding="utf8")
    monkeypatch.setattr(discovery_mod, "_git_files", lambda root: None)
    g = build(tmp_path, jobs=1)
    assert g.stats["discovery"] == "walk"
    assert g.stats["discovery_git_failed"] == 1
    assert "does not honour .gitignore" in capsys.readouterr().err


def test_plain_directory_walk_is_silent(tmp_path, capsys):
    from repo2graph.graph import build

    (tmp_path / "a.py").write_text("def f():\n    pass\n", encoding="utf8")
    build(tmp_path, jobs=1)
    assert "gitignore" not in capsys.readouterr().err


def test_provenance_starts_git_once_for_the_commit_and_asks_the_top_only_for_untracked(
    tmp_path, monkeypatch
):
    import subprocess

    from repo2graph import integrity

    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@e"]
    subprocess.run([*git, "init", "-q"], check=True, stdin=subprocess.DEVNULL)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "c"], check=True)
    calls = []
    real = integrity.run_git

    def spy(root, args, **kwargs):
        calls.append(args)
        return real(root, args, **kwargs)

    monkeypatch.setattr(integrity, "run_git", spy)
    prov = integrity.get_source_provenance(tmp_path)
    assert prov["dirty"] is False
    assert len(prov["short_commit"]) < len(prov["commit"]) == 40
    assert prov["commit"].startswith(prov["short_commit"])
    assert sum(a[0] == "rev-parse" and "HEAD" in a and "--abbrev-ref" not in a for a in calls) == 1
    assert ["rev-parse", "--show-toplevel"] not in calls
    (tmp_path / "new.py").write_text("A = 1\n", encoding="utf8")
    assert integrity.get_source_provenance(tmp_path)["dirty_files"] == 1
    assert ["rev-parse", "--show-toplevel"] in calls
