from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src.release_files import write_text


class AtomicFileTests(TestCase):
    def test_long_destination_name_does_not_expand_temporary_path(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            parent = root / ('d' * max(1, 180-len(str(root))-1))
            parent.mkdir()
            target = parent / ('a' * 64 + '.json')
            write_text(target, '完整原文')
            self.assertEqual(target.read_text(encoding='utf-8'), '完整原文')
            self.assertEqual(list(parent.iterdir()), [target])

    def test_failed_atomic_replace_preserves_previous_file(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / 'pointer.json'
            target.write_text('previous', encoding='utf-8')
            with patch.object(Path, 'replace', side_effect=PermissionError('locked')):
                with self.assertRaises(PermissionError): write_text(target, 'candidate')
            self.assertEqual(target.read_text(encoding='utf-8'), 'previous')
            self.assertEqual(list(target.parent.iterdir()), [target])
