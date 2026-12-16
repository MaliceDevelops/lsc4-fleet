"""game_files.py: Find files' look through the downloads folder, and reading a file off a disc image.
Tests: python -I tests/test_game_files.py"""
import os, shutil, struct, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import config, game_files


class FindFiles(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp().replace('\\', '/')

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_finds_the_xdk_the_image_the_disc_and_the_update_in_one_folder(self):
        d = self.d
        for p in ('/dl/xdk6274/x/XDK/bin/win32/cl.exe', '/dl/game/default.xex',
                  '/dl/TU_1A581VI_000000K000000.0000000000205', '/dl/notes.txt'):
            os.makedirs(os.path.dirname(d + p), exist_ok=True)
            with open(d + p, 'wb') as f:
                f.write(b'LIVE' if 'TU_' in p else b'x')
        os.makedirs(d + '/dl/xdk6274/x/XDK/include/xbox')
        with open(d + '/dl/lsc4.bin', 'wb') as f:
            f.write(b'MZ')
            f.truncate(config.IMAGE_SIZE)
        self.assertEqual(game_files.scan_files(d + '/dl'), {
            'xdk': d + '/dl/xdk6274/x/XDK', 'image': d + '/dl/lsc4.bin', 'xex': d + '/dl/game/default.xex',
            'tu': [d + '/dl/TU_1A581VI_000000K000000.0000000000205']})

    def test_iso_file_reads_a_file_from_the_discs_top_folder(self):
        img = bytearray(0x10000 + 2048 * 40)   # an extracted XISO: the header at 0x10000, the top folder at sector 33
        img[0x10000:0x1001C] = b'MICROSOFT*XBOX*MEDIA' + struct.pack('<II', 33, 2048)
        ents = [(b'a.txt', 36, b'one'), (b'default.xex', 37, b'XEX2 body'), (b'z.bin', 38, b'two')]
        o, offs = 0, []
        for name, _, _ in ents:
            offs.append(o)
            o += (14 + len(name) + 3) & ~3
        folder = bytearray(b'\xff' * 2048)
        for k, (name, at, body) in enumerate(ents):   # a.txt at the top, default.xex its right, z.bin that one's right
            right = offs[k + 1] // 4 if k + 1 < len(ents) else 0
            folder[offs[k]:offs[k] + 14 + len(name)] = struct.pack('<HHIIBB', 0, right, at, len(body), 0, len(name)) + name
            img[at * 2048:at * 2048 + len(body)] = body
        img[33 * 2048:34 * 2048] = folder
        iso = self.d + '/disc.iso'
        with open(iso, 'wb') as f:
            f.write(img)
        with open(game_files.iso_file(iso, 'default.xex', self.d + '/out.xex'), 'rb') as f:
            self.assertEqual(f.read(), b'XEX2 body')
        with self.assertRaisesRegex(ValueError, 'has no nope.xex'):
            game_files.iso_file(iso, 'nope.xex', self.d + '/x')


if __name__ == '__main__':
    unittest.main()
