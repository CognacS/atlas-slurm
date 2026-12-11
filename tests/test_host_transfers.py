import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from slurm_atlas.storage.transfers import pack, unpack, snapshot
from slurm_atlas.storage.volume_files import install
from slurm_atlas.common.errors import AtlasError


class ArchiveTests(unittest.TestCase):
    def test_roundtrip_directory_links_and_empty_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            (source / "data").write_bytes(b"abc\x00" * 10000)
            (source / "empty").touch()
            (source / "nested").mkdir()
            (source / "nested/link").symlink_to("../data")
            snapshot(source, root / "entry", True)
            pack(root / "entry", root / "data.tar")
            output = root / "output"
            output.mkdir()
            entry = unpack(root / "data.tar", output)
            self.assertEqual(
                (entry / "data").read_bytes(), (source / "data").read_bytes()
            )
            self.assertEqual((entry / "nested/link").readlink(), Path("../data"))
            self.assertTrue((entry / "empty").exists())

    def test_archive_cannot_write_through_its_own_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "dest"
            dest.mkdir()
            with tarfile.open(root / "bad.tar", "w") as archive:
                info = tarfile.TarInfo("entry")
                info.type = tarfile.SYMTYPE
                info.linkname = str(root)
                archive.addfile(info)
                data = tarfile.TarInfo("entry/escaped")
                data.size = 3
                archive.addfile(data, io.BytesIO(b"bad"))
            with self.assertRaises((AtlasError, OSError)):
                unpack(root / "bad.tar", dest)
            self.assertFalse((root / "escaped").exists())

    def test_traversal_and_special_entries_are_rejected(self):
        for name, kind in [
            ("../escaped", tarfile.REGTYPE),
            ("entry/../../escaped", tarfile.REGTYPE),
            ("entry", tarfile.LNKTYPE),
            ("entry", tarfile.FIFOTYPE),
        ]:
            with (
                self.subTest(name=name, kind=kind),
                tempfile.TemporaryDirectory() as tmp,
            ):
                root = Path(tmp)
                out = root / "out"
                out.mkdir()
                with tarfile.open(root / "bad.tar", "w") as archive:
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    archive.addfile(info)
                with self.assertRaises(AtlasError):
                    unpack(root / "bad.tar", out)

    def test_recursive_flag_and_no_clobber(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "folder"
            folder.mkdir()
            with self.assertRaisesRegex(AtlasError, "requires -r"):
                snapshot(folder, root / "entry", False)
            source = root / "source"
            source.write_text("new")
            target = root / "target"
            target.write_text("old")
            with self.assertRaisesRegex(AtlasError, "--force"):
                install(root, "target", source, False, False)
            self.assertEqual(target.read_text(), "old")
            install(root, "target", source, True, False)
            self.assertEqual(target.read_text(), "new")


class ManagedHomeTransferTests(unittest.TestCase):
    """Exercise the remote RPC with real directories, aliases and archives."""

    def setUp(self):
        from test_live_files import LiveFilesTests
        from slurm_atlas.hosts.paths import aliases
        from slurm_atlas.hosts.user_home import location

        self.fixture = LiveFilesTests("test_listing_uses_live_data_and_hides_marker")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.service = self.fixture.service
        self.owner = "alice@fbk.eu"
        self.host = "a" * 32
        workspace, home = aliases(self.fixture.storage, "cpu", "main", self.owner)
        self.home = Path(location(self.root, self.owner))
        (self.home / "my-project").mkdir()
        self.alias = home.relative_to(workspace).as_posix()
        self.private = Path(self.fixture.fixture.temp.name) / "private"
        self.private.mkdir()
        self.service.catalogue.change(
            lambda state: state.setdefault("hosts", {}).update(
                {
                    self.host: {
                        "owner": self.owner,
                        "state": "READY",
                        "workspace": self.fixture.workspace,
                        "workspace_path": str(workspace),
                        "home_path": str(home),
                    }
                }
            )
        )

    def transfer(self, direction, path, *, source=None, recursive=False, force=False):
        import os
        import pwd
        from unittest.mock import patch
        from slurm_atlas.storage.transfers import remote

        catalogue = self.service.catalogue
        writer, _ = catalogue.begin(self.fixture.workspace)
        catalogue.change(
            lambda state: catalogue.require_writer(state, writer).update(
                file_operation={"host": self.host}
            )
        )
        request = {
            "choices": {"project": "test"},
            "host": self.host,
            "writer": writer,
            "direction": direction,
            "source": path,
            "destination": path,
            "recursive": recursive,
            "force": force,
        }
        user = list(pwd.getpwuid(os.getuid()))
        user[5] = str(self.private)
        with (
            patch(
                "slurm_atlas.backend.core.Core", return_value=self.fixture.fixture.core
            ),
            patch("pwd.getpwuid", return_value=pwd.struct_passwd(user)),
        ):
            try:
                archive = Path(remote({**request, "action": "prepare"})["archive"])
                if direction == "upload":
                    pack(source, archive)
                    return remote({**request, "action": "commit"})
                output = self.private / ("received-" + writer)
                output.mkdir()
                return unpack(archive, output)
            finally:
                folder = self.private / ".local/share/slurm-atlas-transfers" / writer
                if folder.exists():
                    remote({**request, "action": "cleanup"})
                catalogue.finish(writer)

    def test_file_roundtrip_through_home_alias_and_workspace_root(self):
        source = self.private / "source"
        source.write_bytes(b"data\x00" * 100)
        for path in (self.alias + "/my-project/data.bin", "workspace-file.bin"):
            with self.subTest(path=path):
                self.transfer("upload", path, source=source)
                received = self.transfer("download", path)
                self.assertEqual(received.read_bytes(), source.read_bytes())
        self.assertEqual(
            (self.home / "my-project/data.bin").read_bytes(), source.read_bytes()
        )

    def test_recursive_roundtrip_and_home_directory_download(self):
        source = self.private / "folder"
        (source / "nested").mkdir(parents=True)
        (source / "nested/data").write_bytes(b"recursive bytes")
        self.transfer(
            "upload", self.alias + "/my-project/folder", source=source, recursive=True
        )
        received = self.transfer(
            "download", self.alias + "/my-project/folder", recursive=True
        )
        self.assertEqual((received / "nested/data").read_bytes(), b"recursive bytes")
        home = self.transfer("download", self.alias, recursive=True)
        self.assertEqual(
            (home / "my-project/folder/nested/data").read_bytes(), b"recursive bytes"
        )

    def test_existing_destination_still_requires_force(self):
        source = self.private / "source"
        source.write_text("new")
        target = self.home / "my-project/data"
        target.write_text("old")
        with self.assertRaisesRegex(AtlasError, "--force"):
            self.transfer("upload", self.alias + "/my-project/data", source=source)
        self.assertEqual(target.read_text(), "old")
        self.transfer(
            "upload", self.alias + "/my-project/data", source=source, force=True
        )
        self.assertEqual(target.read_text(), "new")

    def test_redirected_home_alias_is_rejected(self):
        outside = self.private / "outside"
        outside.mkdir()
        (outside / "secret").write_text("private")
        link = self.root / self.alias
        link.unlink()
        link.symlink_to(outside, target_is_directory=True)
        for direction in ("upload", "download"):
            with (
                self.subTest(direction=direction),
                self.assertRaisesRegex(AtlasError, "does not match"),
            ):
                self.transfer(
                    direction, self.alias + "/secret", source=outside / "secret"
                )
        self.assertEqual((outside / "secret").read_text(), "private")

    def test_symlinks_below_home_and_identity_marker_remain_blocked(self):
        outside = self.private / "outside"
        outside.mkdir()
        (outside / "secret").write_text("private")
        (self.home / "my-project/link").symlink_to(outside, target_is_directory=True)
        for path in (
            self.alias + "/my-project/link/secret",
            self.alias + "/my-project/link/../data",
            self.alias + "/../../.atlas-workspace-id",
        ):
            with self.subTest(path=path), self.assertRaises((AtlasError, OSError)):
                self.transfer("download", path)

    def test_parent_swapped_after_validation_cannot_redirect_download(self):
        from unittest.mock import patch
        from slurm_atlas.storage import transfers

        outside = self.private / "outside"
        outside.mkdir()
        (outside / "secret").write_text("private")
        original = transfers.snapshot

        def swap(source, destination, recursive, *, root=None):
            project = self.home / "my-project"
            project.rename(self.home / "original-project")
            project.symlink_to(outside, target_is_directory=True)
            return original(source, destination, recursive, root=root)

        with (
            patch.object(transfers, "snapshot", side_effect=swap),
            self.assertRaises((AtlasError, OSError)),
        ):
            self.transfer("download", self.alias + "/my-project/secret")

    def test_alias_swapped_after_validation_cannot_change_download_source(self):
        from unittest.mock import patch
        from slurm_atlas.storage import transfers

        outside = self.private / "outside"
        outside.mkdir()
        (outside / "data").write_text("private")
        (self.home / "my-project/data").write_text("own data")
        original = transfers.snapshot

        def swap(source, destination, recursive, *, root=None):
            link = self.root / self.alias
            link.unlink()
            link.symlink_to(outside, target_is_directory=True)
            return original(source, destination, recursive, root=root)

        with patch.object(transfers, "snapshot", side_effect=swap):
            received = self.transfer("download", self.alias + "/my-project/data")
        self.assertEqual(received.read_text(), "own data")

    def test_parent_swapped_after_validation_cannot_redirect_upload(self):
        from unittest.mock import patch
        from slurm_atlas.storage import transfers

        outside = self.private / "outside"
        outside.mkdir()
        (outside / "data").write_text("private")
        source = self.private / "source"
        source.write_text("new")
        original = transfers.install

        def swap(root, target, entry, force, recursive):
            project = self.home / "my-project"
            project.rename(self.home / "original-project")
            project.symlink_to(outside, target_is_directory=True)
            return original(root, target, entry, force, recursive)

        with (
            patch.object(transfers, "install", side_effect=swap),
            self.assertRaises((AtlasError, OSError)),
        ):
            self.transfer(
                "upload", self.alias + "/my-project/data", source=source, force=True
            )
        self.assertEqual((outside / "data").read_text(), "private")

    def test_collision_suffixed_alias_uses_the_recorded_home(self):
        from slurm_atlas.hosts.paths import aliases

        link = self.root / self.alias
        link.unlink()
        link.write_text("user file keeps its name")
        workspace, home = aliases(self.fixture.storage, "cpu", "main", self.owner)
        self.alias = home.relative_to(workspace).as_posix()
        self.service.catalogue.change(
            lambda state: state["hosts"][self.host].update(home_path=str(home))
        )
        (self.home / "my-project/data").write_text("suffix works")
        received = self.transfer("download", self.alias + "/my-project/data")
        self.assertEqual(received.read_text(), "suffix works")
        self.assertEqual(link.read_text(), "user file keeps its name")


if __name__ == "__main__":
    unittest.main()
