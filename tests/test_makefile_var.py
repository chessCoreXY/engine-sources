# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests von make_var (SRCS mit Fortsetzungszeilen) an einem eigenen Mini-Makefile

import unittest

from common.errors import EsError
from common.toolchain import make_var

MAKEFILE = """# eigenes Mini-Makefile
CXX = g++
SRCS = a.cpp b.cpp \\
\tsub/c.cpp \\
\td.cpp

OTHER_SRCS = x.cpp
"""


class MakeVarTest(unittest.TestCase):
    def test_continuation_lines(self):
        self.assertEqual(make_var(MAKEFILE, "SRCS"), ["a.cpp", "b.cpp", "sub/c.cpp", "d.cpp"])

    def test_crlf(self):
        self.assertEqual(make_var(MAKEFILE.replace("\n", "\r\n"), "SRCS"), ["a.cpp", "b.cpp", "sub/c.cpp", "d.cpp"])

    def test_exact_name(self):
        self.assertEqual(make_var(MAKEFILE, "OTHER_SRCS"), ["x.cpp"])
        self.assertEqual(make_var(MAKEFILE, "CXX"), ["g++"])

    def test_missing(self):
        with self.assertRaises(EsError) as caught:
            make_var(MAKEFILE, "HEADERS")
        self.assertEqual(caught.exception.rc, 4)


if __name__ == "__main__":
    unittest.main()
