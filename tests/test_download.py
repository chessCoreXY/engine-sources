# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Ladens (urlopen als Mock): .part, Prüfsumme, --offline, neutraler User-Agent

import hashlib
import http.client
import io
import tempfile
import unittest
from pathlib import Path

from common import fetch
from common.errors import EsError
from common.fsutil import WriteGuard

CONTENT = b"test net " * 1000
DIGEST = hashlib.sha256(CONTENT).hexdigest()


class Response(io.BytesIO):
    def __init__(self, data, part):
        super().__init__(data)
        self.part = part
        self.part_seen = False
        self.served = 0

    def read(self, *args):
        self.part_seen = self.part_seen or self.part.exists()
        data = super().read(*args)
        self.served += len(data)
        return data


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dest = Path(self._tmp.name) / "nets" / "nn-test.nnue"
        self.part = self.dest.with_name(self.dest.name + ".part")
        self.requests = []

    def opener(self, data):
        def open_(request, timeout):
            self.requests.append(request)
            self.response = Response(data, self.part)
            return self.response
        return open_

    def test_good(self):
        fetch.download("https://example.invalid/net", self.dest, sha256=DIGEST, size=len(CONTENT), offline=False,
                       guard=WriteGuard(), opener=self.opener(CONTENT))
        self.assertEqual(self.dest.read_bytes(), CONTENT)
        self.assertFalse(self.part.exists())
        self.assertTrue(self.response.part_seen, "geschrieben wird zuerst nach .part")
        agent = self.requests[0].get_header("User-agent")
        self.assertTrue(agent.startswith("engine-sources/"), agent)

    def test_wrong_checksum_removes_part(self):
        with self.assertRaises(EsError) as caught:
            fetch.download("https://example.invalid/net", self.dest, sha256=DIGEST, offline=False,
                           guard=WriteGuard(), opener=self.opener(CONTENT + b"x"))
        self.assertEqual((caught.exception.code, caught.exception.rc), ("net.hash", 4))
        self.assertFalse(self.part.exists())
        self.assertFalse(self.dest.exists())

    def test_offline_missing(self):
        with self.assertRaises(EsError) as caught:
            fetch.download("https://example.invalid/net", self.dest, sha256=DIGEST, offline=True,
                           guard=WriteGuard(), opener=self.opener(CONTENT))
        self.assertEqual((caught.exception.code, caught.exception.rc), ("net.offline_missing", 4))
        self.assertEqual(self.requests, [])

    def test_never_into_cache(self):
        with self.assertRaises(EsError) as caught:
            fetch.download("https://example.invalid/net", self.dest, sha256=DIGEST, offline=False,
                           guard=WriteGuard([self._tmp.name]), opener=self.opener(CONTENT))
        self.assertEqual(caught.exception.code, "fs.write_in_cache")
        self.assertEqual(self.requests, [])

    def test_too_large_stops_early(self):
        """Ein falscher Server füllt nicht die Platte: Abbruch, sobald mehr als size Bytes ankommen."""
        huge = b"x" * (5 << 20)
        with self.assertRaises(EsError) as caught:
            fetch.download("https://example.invalid/net", self.dest, sha256=DIGEST, size=len(CONTENT),
                           offline=False, guard=WriteGuard(), opener=self.opener(huge))
        self.assertEqual((caught.exception.code, caught.exception.rc), ("net.size", 4))
        self.assertLess(self.response.served, len(huge))
        self.assertFalse(self.part.exists())
        with self.assertRaises(EsError) as caught:
            fetch.download("https://example.invalid/net", self.dest, sha256=DIGEST, size=len(CONTENT),
                           offline=False, guard=WriteGuard(), opener=self.opener(CONTENT[:-1]))
        self.assertEqual(caught.exception.code, "net.size")
        self.assertFalse(self.part.exists() or self.dest.exists())

    def test_broken_connection(self):
        class Broken(Response):
            def read(self, *args):
                raise http.client.IncompleteRead(b"abc", 100)

        def open_(request, timeout):
            return Broken(b"", self.part)

        with self.assertRaises(EsError) as caught:
            fetch.download("https://example.invalid/net", self.dest, sha256=DIGEST, size=len(CONTENT),
                           offline=False, guard=WriteGuard(), opener=open_)
        self.assertEqual((caught.exception.code, caught.exception.rc), ("net.download", 4))
        self.assertFalse(self.part.exists())


if __name__ == "__main__":
    unittest.main()
