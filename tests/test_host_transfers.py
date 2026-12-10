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


if __name__ == "__main__":
    unittest.main()
