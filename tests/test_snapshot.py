import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research_snapshot import load_snapshot, snapshot, verify


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'source'
        self.root.mkdir()
        self.write('common/config.json', b'{"seed": 123}')
        self.write('models/analysis.R', b'print(1)\n')
        self.write('models/helper.R', b'print(2)\n')
        self.write('models/cache/unused.txt', b'unused')
        self.write('outside.txt', b'outside')
        self.dest = self.base / 'snap'

    def write(self, rel, content):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def create(self, **kwargs):
        return snapshot(root=self.root, destination=self.dest, **kwargs)

    def test_copy_preserves_bytes_paths_and_hash(self):
        snap = self.create(paths=['models/analysis.R', 'common'])
        self.assertEqual([r.path for r in snap.files], ['common/config.json', 'models/analysis.R'])
        for r in snap.files:
            content = (self.root / r.path).read_bytes()
            self.assertEqual((snap.files_root / r.path).read_bytes(), content)
            self.assertEqual(r.sha256, hashlib.sha256(content).hexdigest())
            self.assertEqual(r.size, len(content))
        self.assertTrue(verify(snap).ok)
        self.assertEqual(load_snapshot(self.dest), snap)

    def test_copy_independent_of_source(self):
        snap = self.create()
        shutil.rmtree(self.root)
        self.assertTrue(verify(snap).ok)

    def test_reference_does_not_copy_data(self):
        snap = self.create(mode='reference')
        self.assertEqual([p.name for p in self.dest.iterdir()], ['snapshot.json'])
        self.assertEqual(snap.files_root, self.root.resolve())
        self.assertTrue(verify(snap).ok)

    def test_verify_on_other_location(self):
        snap = self.create(mode='reference')
        replica = self.base / 'replica'
        shutil.copytree(self.root, replica)
        self.assertTrue(verify(snap, root=replica).ok)
        self.assertFalse((replica / 'snapshot.json').exists())

    def test_changes_removals_additions(self):
        snap = self.create(mode='reference', paths=['models'])
        self.write('models/analysis.R', b'print(9)\n')  # same length
        (self.root / 'models/helper.R').unlink()
        self.write('models/new.R', b'new')
        self.write('unrelated.txt', b'ignored')
        result = verify(snap)
        self.assertFalse(result.ok)
        self.assertEqual(result.changed, ('models/analysis.R',))
        self.assertEqual(result.missing, ('models/helper.R',))
        self.assertEqual(result.unexpected, ('models/new.R',))

    def test_copy_verify_detects_added_file(self):
        snap = self.create(paths=['models'])
        (snap.files_root / 'models/new.R').write_text('new')
        self.assertEqual(verify(snap).unexpected, ('models/new.R',))

    def test_exclusions_and_overlapping_selection(self):
        snap = self.create(paths=['models', 'models/analysis.R', 'common'], exclude=['models/cache'])
        self.assertEqual([r.path for r in snap.files], ['common/config.json', 'models/analysis.R', 'models/helper.R'])
        self.assertTrue(verify(snap).ok)
        self.assertFalse((snap.files_root / 'models/cache').exists())

    def test_excluded_paths_do_not_affect_reference(self):
        snap = self.create(mode='reference', exclude=['models/cache'])
        self.write('models/cache/added.txt', b'ignored')
        self.assertTrue(verify(snap).ok)

    def test_empty_directory_does_not_affect_identity(self):
        (self.root / 'models/empty').mkdir()
        snap = self.create(paths=['models', 'models/empty'])
        self.assertTrue((snap.files_root / 'models/empty').is_dir())
        self.assertTrue(verify(snap).ok)

    def test_no_overwrite(self):
        self.create()
        before = (self.dest / 'snapshot.json').read_bytes()
        with self.assertRaises(FileExistsError):
            self.create()
        self.assertEqual((self.dest / 'snapshot.json').read_bytes(), before)

    def test_missing_selection(self):
        with self.assertRaises(FileNotFoundError):
            self.create(paths=['missing'])
        self.assertFalse(self.dest.exists())

    def test_empty_selection(self):
        with self.assertRaises(ValueError):
            self.create(paths=['models'], exclude=['models'])
        self.assertFalse(self.dest.exists())

    def test_nested_destination_rejected(self):
        with self.assertRaises(ValueError):
            snapshot(root=self.root, destination=self.root / 'models/snap', paths=['models'])
        self.assertFalse((self.root / 'models/snap').exists())

    def test_nested_destination_outside_selection(self):
        snap = snapshot(root=self.root, destination=self.root / 'snapshots/code', paths=['models'])
        self.assertTrue(verify(snap).ok)

    def test_nested_destination_excluded(self):
        snap = snapshot(root=self.root, destination=self.root / 'snapshots/code', exclude=['snapshots'])
        self.assertTrue(verify(snap).ok)

    def test_reject_unsafe_paths(self):
        for value in ['../outside', '/absolute', 'D:/drive', 'a\\b', '']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.create(paths=[value])

    def test_unicode_and_binary(self):
        rel = 'models/日本語 データ.mat'
        content = bytes(range(256)) * 17
        self.write(rel, content)
        snap = self.create(paths=[rel])
        self.assertEqual((snap.files_root / rel).read_bytes(), content)
        self.assertTrue(verify(load_snapshot(self.dest)).ok)

    def test_reject_symlink_even_in_selected_ancestor(self):
        link = self.root / 'alias'
        try:
            link.symlink_to(self.root / 'models', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        with self.assertRaises(ValueError):
            self.create(paths=['alias/analysis.R'])
        with self.assertRaises(ValueError):
            self.create()
        snap = self.create(exclude=['alias'])
        self.assertTrue(verify(snap).ok)

    def test_load_does_not_hash(self):
        self.create()
        with patch('research_snapshot.core._fingerprint', side_effect=AssertionError('must not hash')):
            self.assertEqual(load_snapshot(self.dest).mode, 'copy')

    def test_invalid_manifest(self):
        snap = self.create()
        manifest = json.loads(snap.manifest_path.read_text())
        manifest['files'][0]['path'] = '../escape'
        snap.manifest_path.write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            load_snapshot(self.dest)

    def test_unknown_schema_rejected(self):
        snap = self.create()
        manifest = json.loads(snap.manifest_path.read_text())
        manifest['schema_version'] = 99
        snap.manifest_path.write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            load_snapshot(self.dest)

    def test_cleanup_on_copy_failure(self):
        with patch('research_snapshot.core.shutil.copyfile', side_effect=OSError('simulated failure')):
            with self.assertRaises(OSError):
                self.create()
        self.assertFalse(self.dest.exists())
        self.assertTrue((self.root / 'models/analysis.R').exists())

    def test_missing_selected_directory(self):
        snap = self.create(mode='reference', paths=['models'])
        shutil.rmtree(self.root / 'models')
        self.assertEqual(verify(snap).missing, tuple(r.path for r in snap.files))


if __name__ == '__main__':
    unittest.main()
