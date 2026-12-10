import hashlib
from pathlib import Path
import tempfile
import threading
import unittest

from slurm_atlas.common.errors import AtlasError, ConcurrentUpdate
from slurm_atlas.storage.filesystem import capture, restore
from slurm_atlas.jobs.script import duration, output_path, parse_request
from slurm_atlas.storage.catalogue import Catalogue, merge


class MemoryObjects:
    def __init__(self):
        self.data = {}
        self.lock = threading.Lock()
        self.serial = 0

    def get(self, key):
        with self.lock:
            return self.data.get(key)

    def put(self, key, data, previous=None):
        with self.lock:
            old = self.data.get(key)
            if (old[1] if old else None) != previous:
                raise ConcurrentUpdate()
            self.serial += 1
            self.data[key] = (bytes(data), str(self.serial))
            return str(self.serial)

    def delete(self, key):
        with self.lock:
            self.data.pop(key, None)

    def list(self, prefix):
        return [k for k in self.data if k.startswith(prefix)]


def file(content, time=1):
    return {
        "type": "file",
        "hash": content,
        "blob": content,
        "mode": 0o644,
        "mtime_ns": time,
    }


def directory():
    return {"type": "directory", "mode": 0o755, "mtime_ns": 1}


class ScriptTests(unittest.TestCase):
    def test_directives_stop_at_first_command_and_cli_overrides(self):
        script = "#!/bin/bash\n#SBATCH -c 2\n#SBATCH --mem=8G --gres=gpu:a40:1\necho ok\n#SBATCH --partition=ignored\n"
        r = parse_request(script, ["-c", "4"])
        self.assertEqual(
            (r.cpus, r.memory, r.gpu_type, r.gpus), (4, 8 * 1024**3, "a40", 1)
        )

    def test_unsupported_is_not_silently_ignored(self):
        for flag in [
            "--partition=gpu",
            "--export=ALL",
            "--chdir=/tmp",
            "--open-mode=append",
            "--nodes=2",
        ]:
            with self.assertRaises(AtlasError):
                parse_request("#!/bin/bash\n#SBATCH " + flag + "\ntrue\n")

    def test_time_and_output(self):
        self.assertEqual(duration("1-02:03:04"), 93840)
        self.assertEqual(duration("0"), 0)
        self.assertEqual(output_path("logs/%%j-%j.out", "abc"), "logs/%j-abc.out")
        for value in ["../bad", "/tmp/bad", "%x.out"]:
            with self.assertRaises(AtlasError):
                output_path(value, "abc")


class MergeTests(unittest.TestCase):
    def test_disjoint_changes_and_untouched_remote_file(self):
        base = {"a": file("old"), "b": file("old")}
        local = {**base, "a": file("A")}
        remote = {**base, "b": file("B")}
        result, conflicts = merge(base, local, remote, {}, "job")
        self.assertEqual((result["a"]["hash"], result["b"]["hash"]), ("A", "B"))
        self.assertFalse(conflicts)

    def test_conflict_retains_alternatives_and_latest_source(self):
        base = {"a": file("old")}
        local = {"a": file("A")}
        remote = {"a": file("B")}
        tree, c = merge(base, local, remote, {}, "job")
        self.assertEqual(c["a"]["variants"]["job"]["a"]["hash"], "A")
        tree, c = merge(local, {"a": file("C")}, tree, c, "job")
        self.assertEqual(c["a"]["variants"]["job"]["a"]["hash"], "C")
        self.assertEqual(len(c["a"]["variants"]), 2)

    def test_identical_content_only_timestamp_differs(self):
        tree, c = merge(
            {"a": file("old")}, {"a": file("new", 2)}, {"a": file("new", 3)}, {}, "job"
        )
        self.assertFalse(c)
        self.assertEqual(tree["a"]["mtime_ns"], 3)

    def test_directory_deletion_vs_added_child_is_structural_conflict(self):
        base = {"d": directory(), "d/a": file("a")}
        remote = {**base, "d/b": file("b")}
        tree, c = merge(base, {}, remote, {}, "job")
        self.assertIn("d", c)
        self.assertEqual(tree, remote)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.objects = MemoryObjects()
        self.now = 1000
        self.catalogue = Catalogue(self.objects, lambda: self.now)
        self.catalogue.change(
            lambda s: s["images"].update({"test": {"current": "v1", "revisions": {}}})
        )
        self.workspace = self.catalogue.workspace("main", "test", True)

    def save(self, root, writer, base):
        files, busy = capture(root, self.catalogue, writer, base)
        key, _ = self.catalogue.publish(self.workspace, writer, base, files)
        return files, key, busy

    def test_roundtrip_hidden_file_symlink_permissions_and_deletion(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            root = Path(a)
            (root / ".hidden").write_bytes(b"hello")
            (root / "run").write_text("hi")
            (root / "run").chmod(0o755)
            (root / "link").symlink_to("/external/not-copied")
            writer, _ = self.catalogue.begin(self.workspace)
            files, key, busy = self.save(root, writer, {})
            restore(b, self.catalogue.manifest(key), self.objects)
            self.assertEqual((Path(b) / ".hidden").read_bytes(), b"hello")
            self.assertEqual(
                (Path(b) / "link").readlink(), Path("/external/not-copied")
            )
            self.assertEqual((Path(b) / "run").stat().st_mode & 0o777, 0o755)
            (root / ".hidden").unlink()
            files, key, _ = self.save(root, writer, files)
            self.assertNotIn(".hidden", self.catalogue.manifest(key)["files"])

    def test_old_local_tree_cannot_rollback_other_job(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            wa, _ = self.catalogue.begin(self.workspace)
            wb, _ = self.catalogue.begin(self.workspace)
            (Path(a) / "a").write_text("A")
            self.save(Path(a), wa, {})
            (Path(b) / "b").write_text("B")
            _, key, _ = self.save(Path(b), wb, {})
            self.assertEqual(set(self.catalogue.manifest(key)["files"]), {"a", "b"})

    def test_archive_threshold_and_protected_blob_cleanup(self):
        with tempfile.TemporaryDirectory() as a:
            root = Path(a)
            (root / "a").write_text("one")
            w, _ = self.catalogue.begin(self.workspace, lease=90000)
            f, k, _ = self.save(root, w, {})
            reader, _ = self.catalogue.begin(self.workspace, lease=90000)
            self.catalogue.finish(w)
            self.now += 86401
            w, _ = self.catalogue.begin(self.workspace)
            (root / "a").write_text("two")
            f, k, _ = self.save(root, w, f)
            state = self.catalogue.read()
            self.assertEqual(len(state["workspaces"][self.workspace]["history"]), 1)
            self.assertEqual(self.catalogue.collect(), 0)
            self.catalogue.finish(w)

    def test_restore_cannot_write_through_link(self):
        manifest = {
            "files": {
                "d": {
                    "type": "symlink",
                    "target": "/tmp",
                    "mode": 0o777,
                    "mtime_ns": 1,
                },
                "d/escape": file("x"),
            }
        }
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(AtlasError):
                restore(root, manifest, self.objects)

    def test_expired_writer_is_fenced(self):
        w, _ = self.catalogue.begin(self.workspace)
        self.now += 901
        with self.assertRaises(AtlasError):
            self.catalogue.publish(self.workspace, w, {}, {})


if __name__ == "__main__":
    unittest.main()


class MoreMergeTests(unittest.TestCase):
    def test_promoting_subtree_conflict_preserves_earlier_writer(self):
        base = {"d": directory(), "d/a": file("old")}
        current = {"d": directory(), "d/a": file("A")}
        tree, c = merge(
            base, {"d": directory(), "d/a": file("B")}, current, {}, "writerB"
        )
        tree, c = merge(base, {}, tree, c, "deleter")
        self.assertIn("writerB", c["d"]["variants"])
        self.assertEqual(c["d"]["variants"]["writerB"]["d/a"]["hash"], "B")


class CurrentAlternativeTests(unittest.TestCase):
    def test_original_writer_replaces_own_variant_instead_of_adding_stale_current(self):
        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        a, _ = c.begin(ws, "A")
        b, _ = c.begin(ws, "B")
        c.publish(ws, a, {}, {"x": file("A1")})
        c.publish(ws, b, {}, {"x": file("B1")})
        c.publish(ws, a, {"x": file("A1")}, {"x": file("A2")})
        m = c.manifest(c.read()["workspaces"][ws]["head"])
        self.assertEqual(set(m["conflicts"]["x"]["variants"]), {"A", "B"})
        self.assertEqual(m["conflicts"]["x"]["variants"]["A"]["x"]["hash"], "A2")


class ReviewRegressionTests(unittest.TestCase):
    def test_owner_deleting_directory_cannot_discard_other_writers_child(self):
        base = {"d": directory(), "d/a": file("A")}
        current = {**base, "d/b": file("B")}
        _, conflicts = merge(base, {}, current, {}, "owner", {"d": "owner"})
        variants = conflicts["d"]["variants"]
        self.assertTrue(any("d/b" in v for v in variants.values()))
        self.assertTrue(any(not v for v in variants.values()))

    def test_file_vs_remote_directory_retains_full_remote_subtree(self):
        _, conflicts = merge(
            {"d": file("base")},
            {"d": file("new")},
            {"d": directory(), "d/a": file("child")},
            {},
            "writer",
        )
        self.assertIn("d/a", conflicts["d"]["variants"]["current"])

    def test_structural_conflict_roots_never_overlap(self):
        base = {"a": directory(), "a/b": directory(), "a/b/c": file("old")}
        _, conflicts = merge(base, {}, {"a": directory()}, {}, "writer")
        self.assertFalse(
            any(q.startswith(p + "/") for p in conflicts for q in conflicts if p != q)
        )

    def test_local_previous_blob_remains_usable_after_remote_delete_and_gc(self):
        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            root = Path(a)
            (root / "a").write_text("same bytes")
            wa, _ = c.begin(ws, "A")
            previous, _ = capture(root, c, wa, {})
            first, _ = c.publish(ws, wa, {}, previous)
            wb, _ = c.begin(ws, "B")
            remote = c.manifest(first)["files"]
            c.publish(ws, wb, remote, {})
            (root / "b").write_text("independent")
            current, _ = capture(root, c, wa, previous)
            c.publish(ws, wa, previous, current)
            c.collect()
            (root / "a").chmod(0o755)
            updated, _ = capture(root, c, wa, current)
            key, _ = c.publish(ws, wa, current, updated)
            alternative = c.manifest(key)["conflicts"]["a"]["variants"]["A"]
            self.assertIsNotNone(objects.get(alternative["a"]["blob"]))
            restore(b, {"files": alternative}, objects)
            self.assertEqual((Path(b) / "a").read_text(), "same bytes")

    def test_resolved_deletion_clears_previous_owner(self):
        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        wa, _ = c.begin(ws, "A")
        wb, _ = c.begin(ws, "B")
        c.publish(ws, wa, {}, {"x": file("A")})
        c.publish(ws, wb, {}, {"x": file("B")})
        c.resolve(ws, "x", delete=True)
        self.assertNotIn(
            "x", c.manifest(c.read()["workspaces"][ws]["head"]).get("owners", {})
        )

    def test_staging_disk_error_is_not_silently_reported_as_busy(self):
        from unittest.mock import patch

        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        writer, _ = c.begin(ws)
        original = Path.open

        def full(path, mode="r", *args, **kwargs):
            if path.name == "content" and "w" in mode:
                raise OSError(28, "No space left on device")
            return original(path, mode, *args, **kwargs)

        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "file").write_text("bytes")
            with patch.object(Path, "open", new=full), self.assertRaises(AtlasError):
                capture(root, c, writer, {})


class CleanupTests(unittest.TestCase):
    def test_reupload_same_hash_during_old_key_deletion_gets_unique_key(self):
        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "file"
            path.write_text("data")
            writer, _ = c.begin(ws)
            digest = hashlib.sha256(b"data").hexdigest()
            old = c.blob(writer, digest, path)
            c.finish(writer)
            new_writer, _ = c.begin(ws)
            new_key = []
            original = objects.delete

            def delayed(key):
                if key == old:
                    new_key.append(c.blob(new_writer, digest, path))
                original(key)

            objects.delete = delayed
            c.collect()
            self.assertNotEqual(old, new_key[0])
            self.assertIsNotNone(objects.get(new_key[0]))
            self.assertIsNone(objects.get(old))

    def test_resolve_rejects_changed_head(self):
        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        a, _ = c.begin(ws, "A")
        b, _ = c.begin(ws, "B")
        c.publish(ws, a, {}, {"x": file("A")})
        head, _ = c.publish(ws, b, {}, {"x": file("B")})
        c.resolve(ws, "x", variant="A", expected=head)
        with self.assertRaises(AtlasError):
            c.resolve(ws, "x", variant="B", expected=head)


class StorageFollowupTests(unittest.TestCase):
    def test_fenced_job_writer_is_rejected_immediately_and_reclaimed(self):
        c = Catalogue(MemoryObjects())
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        c.change(lambda s: s["jobs"].update({"job": {"workspace": ws}}))
        writer, _ = c.begin(ws, "job", lease=90000)
        c.change(lambda s: s["jobs"]["job"].update(fenced=True))
        with self.assertRaises(AtlasError):
            c.renew(writer)
        c.collect()
        self.assertNotIn(writer, c.read()["writers"])

    def test_parent_deletion_promotes_existing_deleted_child_conflict(self):
        base = {"d": directory(), "d/f": file("before")}
        conflict = {
            "d/f": {
                "base": {"d/f": file("before")},
                "variants": {"other": {"d/f": file("changed")}, "current": {}},
            }
        }
        files, unresolved = merge(base, {}, {"d": directory()}, conflict, "deleting")
        self.assertEqual(set(unresolved), {"d"})
        self.assertEqual(unresolved["d"]["variants"]["other"]["d/f"]["hash"], "changed")
        self.assertEqual(files["d"]["type"], "directory")

    def test_repeated_directory_conflict_preserves_original_base(self):
        original = {"d": directory(), "d/f": file("before")}
        local = {"d": directory(), "d/f": file("one")}
        files, conflict = merge(original, local, {}, {}, "job")
        updated = {**local, "d/h": file("two")}
        _, conflict = merge(local, updated, files, conflict, "job")
        self.assertEqual(conflict["d"]["base"]["d/f"]["hash"], "before")
        self.assertEqual(conflict["d"]["variants"]["job"]["d/h"]["hash"], "two")

    def test_cleanup_reindexes_live_duplicate_content(self):
        objects = MemoryObjects()
        c = Catalogue(objects)
        c.change(lambda s: s["images"].update({"image": {"current": "v1"}}))
        ws = c.workspace("main", "image", True)
        objects.put("objects/unused", b"same")
        objects.put("objects/live", b"same")
        entry = {**file("same-hash"), "blob": "objects/live"}
        head = c.save_manifest({"file": entry}, {})
        c.change(
            lambda s: (
                s["workspaces"][ws].update(head=head),
                s["blobs"].update({"same-hash": "objects/unused"}),
            )
        )
        c.collect()
        self.assertEqual(c.read()["blobs"]["same-hash"], "objects/live")
        self.assertIsNone(objects.get("objects/unused"))
        self.assertIsNotNone(objects.get("objects/live"))
