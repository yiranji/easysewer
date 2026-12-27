"""Physical lines and token boundaries in the default INP reader."""

import codecs
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from easysewer import Model
from easysewer.io.inp import InpDocument, _fast_read


class FastInpLexingTests(unittest.TestCase):
    def test_physical_lines_offsets_and_lazy_token_spans(self):
        text = (
            ' \t; before\r\n\r[ junctions ] ; note\n'
            '  \u4e95A   1\t2; data\r\n\t \r'
            '[JUNCTIONS]\nB 3 4'
        )
        for suffix in ('', '\n', '\r', '\r\n'):
            with self.subTest(suffix=suffix):
                doc = _fast_read._Document(text + suffix, 'utf-8', 'example.inp')
                checked = InpDocument.from_text(text + suffix, source='example.inp')
                self.assertEqual(len(doc.lines), 7)
                self.assertEqual(len(doc.find_sections('junctions')), 2)
                self.assertEqual([row.number for row in doc.records('[junctions]')], [4, 7])
                for row, expected in zip(doc.lines, checked.lines, strict=True):
                    for attr in ('raw', 'content', 'newline', 'number', 'start', 'end',
                                 'section', 'kind', 'values', 'comment'):
                        self.assertEqual(getattr(row, attr), getattr(expected, attr))
                    if row.kind == 'data':
                        self.assertEqual(row.tokens, expected.tokens)
                        self.assertIs(row.tokens, row.tokens)
        self.assertEqual(_fast_read._Document('', 'utf-8', None).lines, ())

    def test_only_spaces_and_tabs_separate_fields(self):
        for separator in ('\v', '\f', '\x1c', '\x1d', '\x1e', '\x1f', '\x85',
                          '\u00a0', '\u1680', '\u2002', '\u2028', '\u2029', '\u3000'):
            with self.subTest(separator=separator):
                name = 'A' + separator + 'B'
                text = f'[JUNCTIONS]\r\n{name} \t 1  2 \t; extra\rC 3 4'
                doc = _fast_read._Document(text, 'utf-8', None)
                self.assertEqual(len(doc.lines), 3)
                self.assertEqual(doc.lines[1].values, (name, '1', '2'))
                self.assertEqual(doc.lines[2].start, text.index('C 3'))
                self.assertEqual(''.join(row.raw for row in doc.lines), text)

    def test_title_comments_and_quoted_paths(self):
        text = (
            '[TITLE]\nA "title; unbalanced quotes are prose\n'
            '  ; [not a header]\n[Timeseries] ; comment\n'
            'A FILE "C:\\rain data\\event.dat"\t; "ignored"\n'
            'B FILE ""\n'
        )
        doc = _fast_read._Document(text, 'utf-8', None)
        self.assertEqual(doc.lines[1].kind, 'raw')
        self.assertEqual(doc.lines[1].values, ())
        self.assertEqual(doc.lines[2].kind, 'comment')
        self.assertEqual(doc.lines[4].values, ('A', 'FILE', r'C:\rain data\event.dat'))
        self.assertEqual(doc.lines[4].comment, '; "ignored"')
        self.assertEqual(doc.lines[5].values, ('B', 'FILE', ''))
        with self.assertRaisesRegex(ValueError, 'Unterminated quoted INP token'):
            _fast_read._Document('[TIMESERIES]\nA FILE "before; after"', 'utf-8', None)

    def test_utf8_bom_is_excluded_from_offsets_and_reproduced_on_export(self):
        raw = codecs.BOM_UTF8 + '[JUNCTIONS]\r\n\u4e95 1 2'.encode('utf-8')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bom.inp'
            path.write_bytes(raw)
            with patch.object(_fast_read, 'read_document_into') as decode:
                _fast_read.read_into(Model(), path, encoding='utf-8')
                doc = decode.call_args.args[1]
            self.assertEqual(doc.lines[0].start, 0)
            self.assertEqual(doc.lines[1].start, len('[JUNCTIONS]\r\n'))
            self.assertEqual(doc.lines[1].values, ('\u4e95', '1', '2'))
            self.assertEqual(doc.to_bytes(), raw)
