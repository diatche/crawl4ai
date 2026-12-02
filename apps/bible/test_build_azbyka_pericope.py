"""Offline CLI regressions; run with pytest or python -m unittest discover -s apps/bible."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).parent
WORK = 'https://azbyka.ru/otechnik/Avtor/razbor/'
LEMMA = 'Ст. 20-22 **Слово о мире.**'


def section(*paragraphs, author='Анна Петрова', title='Разбор', url: str | None = WORK, sep='\n\n'):
    credit = f'[{title}]({url})\n' if url else ''
    return f'##  {author} \n' + sep.join(paragraphs) + '\n' + credit


class PericopeTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root / 'raw'

    def page(self, verse, body, chapter=13, crlf=False):
        path = self.raw / 'Hebr' / f'Hebr.{chapter}' / f'Hebr.{chapter}.{verse}.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        text = (f'# Толкования: глава {chapter} стих {verse}\n'
                f'<https://azbyka.ru/biblia/in/?Hebr.{chapter}:{verse}>\n\n'
                f'> Подлинная цитата {verse}.\n{body}')
        path.write_bytes((text.replace('\n', '\r\n') if crlf else text).encode())
        return path

    def run_cli(self, spec='Hebr.13:20-21', name='out', status=0):
        out = self.root / name
        result = subprocess.run([sys.executable, str(HERE / 'build_azbyka_pericope.py'),
                                 '--pericope', spec, '--input-base', str(self.raw),
                                 '--output-dir', str(out)], capture_output=True, text=True)
        self.assertEqual(result.returncode, status, result.stderr)
        if status == 2:
            return out, {}
        inv = json.loads((out / 'inventory.json').read_bytes())
        for note in inv['notes']:
            data = (out / note['path']).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), note['sha256'])
            blocks = {block['anchor']: block for block in note['blocks']}
            pages = {page['path']: page for page in inv['pages']}
            for w in note['witnesses']:
                capture = (self.raw / w['page']).read_bytes()
                self.assertEqual(hashlib.sha256(capture).hexdigest(), pages[w['page']]['sha256'])
                a, b = w['paragraph_interval']
                retained = blocks[w['anchor']]['paragraph_spans'][a:b]
                original = [capture[i:j].replace(b'\r\n', b'\n') for i, j in w['paragraph_spans']]
                self.assertTrue(original)
                self.assertEqual(original, [data[i:j].replace(b'\r\n', b'\n') for i, j in retained])
                for credit in w['credits']:
                    i, j = credit['span']
                    self.assertIn(capture[i:j], data)
            for block in note['blocks']:
                i, j = block['payload_span']
                self.assertEqual(hashlib.sha256(data[i:j]).hexdigest(), block['payload_sha256'])
        return out, inv

    def payloads(self, out, note):
        data = (out / note['path']).read_bytes()
        return [data[i:j] for i, j in (b['payload_span'] for b in note['blocks'])]

    def only_note(self, inv):
        self.assertEqual(len(inv['notes']), 1, inv)
        return inv['notes'][0]

    def test_equal_repeated_multi_verse_fixture_and_replay(self):
        fixture = (HERE / 'fixtures/azbyka/Hebr/Hebr.13/Hebr.13.20.md').read_bytes()
        first = self.page(20, '')
        first.write_bytes(fixture)
        second = self.page(21, '')
        alternate = fixture.replace(b':20>', b':21>').replace('стих 20'.encode(), 'стих 21'.encode())
        second.write_bytes(alternate.replace(b'\n\n', b'\n\n\n').replace(b'\n', b'\r\n'))
        out, inv = self.run_cli('Heb.13:20,21')
        note = self.only_note(inv)
        self.assertEqual(inv['pericope'], 'Hebr.13:20-21')
        body = fixture[fixture.index('Ст. '.encode()):fixture.index('[Толкование'.encode())]
        self.assertEqual(self.payloads(out, note), [body])
        self.assertEqual([w['disposition'] for w in note['witnesses']], ['kept', 'equal'])
        text = (out / note['path']).read_text()
        for v in (20, 21):
            self.assertIn(f'https://azbyka.ru/biblia/in/?Hebr.13:{v}', text)
        saved = first.read_bytes()
        first.unlink()
        first.write_bytes(saved)  # Reverse input file insertion order.
        replay, _ = self.run_cli(name='replay')
        self.assertEqual({p.relative_to(out): p.read_bytes() for p in out.rglob('*') if p.is_file()},
                         {p.relative_to(replay): p.read_bytes() for p in replay.rglob('*') if p.is_file()})

    def test_containment_keeps_later_longer_original_and_refrain(self):
        shared = 'Строка  \nс [ссылкой](https://azbyka.ru/biblia/?Hebr.13:20).'
        self.page(20, section(shared))
        self.page(21, section('Вступление.', shared, 'Рефрен.', 'Рефрен.', sep='\n \n\n'), crlf=True)
        out, inv = self.run_cli()
        note = self.only_note(inv)
        self.assertEqual(self.payloads(out, note), [('\n \n\n'.join(
            ['Вступление.', shared, 'Рефрен.', 'Рефрен.']) + '\n').replace('\n', '\r\n').encode()])
        self.assertEqual([w['disposition'] for w in note['witnesses']], ['contained', 'kept'])
        self.assertEqual(note['witnesses'][0]['paragraph_interval'], [1, 2])

    def test_unique_overlap_and_later_containment_at_the_join(self):
        self.page(20, section(LEMMA + '\nПервый абзац.', 'Общая мысль.', 'Общее продолжение.'))
        self.page(21, section('Общая мысль.', 'Общее продолжение.', 'Заключение.'))
        self.page(22, section('Общее продолжение.', 'Заключение.'))
        # An established work-unit fragment, shared by all three occurrences.
        for page in self.raw.rglob('*.md'):
            page.write_bytes(page.read_bytes().replace(WORK.encode(), (WORK + '#beseda_34').encode()))
        out, inv = self.run_cli('Hebr.13:20-22')
        note = self.only_note(inv)
        expected = LEMMA + '\nПервый абзац.\n\nОбщая мысль.\n\nОбщее продолжение.\n\nЗаключение.\n'
        self.assertEqual(self.payloads(out, note), [expected.encode()])
        self.assertEqual([w['disposition'] for w in note['witnesses']], ['kept', 'overlap', 'contained'])

    def test_changed_word_distinct_authors_and_works(self):
        self.page(20, section('Слово о мире.') + section('Слово о мире.', author='Пётр Иванов'))
        self.page(21, section('Слово о мире.', url=WORK + 'drugoj', title='Другой труд') +
                  section('Слово о вере.'))
        out, inv = self.run_cli()
        self.assertEqual(len(inv['notes']), 3)
        self.assertCountEqual([p for n in inv['notes'] for p in self.payloads(out, n)],
                              ['Слово о мире.\n'.encode()] * 3 + ['Слово о вере.\n'.encode()])

    def test_later_witness_contained_only_after_the_join(self):
        url = WORK + '#unit'
        self.page(20, section('Начало.', 'Первая мысль.', 'Связь.', url=url))
        self.page(21, section('Связь.', 'Вторая мысль.', 'Финал.', url=url))
        self.page(22, section('Первая мысль.', 'Связь.', 'Вторая мысль.', url=url))
        out, inv = self.run_cli('Hebr.13:20-22')
        note = self.only_note(inv)
        self.assertEqual(len(self.payloads(out, note)), 1)
        self.assertEqual([w['disposition'] for w in note['witnesses']], ['kept', 'overlap', 'contained'])
        self.assertEqual(note['witnesses'][2]['paragraph_interval'], [1, 4])

    def test_conflicting_unit_dates_locators_and_language(self):
        for p in (20, 21):
            self.page(p, section('Рефрен.', url=WORK + f'#sermon-{p}') +
                      section(f'### Проповедь\n{p}.11.1957', 'Рефрен.', url=WORK + 'dated') +
                      section(f'<!-- lang: {"ru" if p == 20 else "uk"} -->\nРефрен.', url=WORK + 'edition'))
        out, inv = self.run_cli()
        self.assertCountEqual([len(self.payloads(out, n)) for n in inv['notes']], [2, 2, 1, 1])
        self.assertTrue(all(w['disposition'] == 'kept' for n in inv['notes'] for w in n['witnesses']))

    def test_ambiguous_overlap_preserves_full_variants(self):
        url = WORK + '#unit'
        self.page(20, section('Начало.', 'Общая мысль.', 'Общая мысль.', url=url))
        self.page(21, section('Общая мысль.', 'Финал.', url=url))
        out, inv = self.run_cli()
        note = self.only_note(inv)
        self.assertEqual(len(self.payloads(out, note)), 2)
        self.assertTrue(note['ambiguities'])

    def test_overlap_branches_and_bare_quotes_are_not_joined(self):
        url = WORK + '#unit'
        self.page(20, section('Начало.', 'Общая мысль.', url=url) +
                  section('Введение.', '> Слово.', title='Цитаты', url=WORK + 'quote#unit'))
        self.page(21, section('Общая мысль.', 'Первый конец.', url=url) +
                  section('> Слово.', 'Толкование.', title='Цитаты', url=WORK + 'quote#unit'))
        self.page(22, section('Общая мысль.', 'Второй конец.', url=url))
        out, inv = self.run_cli('Hebr.13:20-22')
        self.assertCountEqual([len(self.payloads(out, n)) for n in inv['notes']], [2, 3])
        self.assertTrue(all(n['ambiguities'] for n in inv['notes']))

    def test_same_page_treatments_are_not_reduced_even_via_another_page(self):
        block = section('Одна и та же строка.')
        self.page(20, block + block)
        self.page(21, block)
        out, inv = self.run_cli()
        note = self.only_note(inv)
        self.assertEqual(len(self.payloads(out, note)), 3)
        self.assertTrue(note['ambiguities'])

    def test_unresolved_byline_uncredited_tail_and_isolated_good_author(self):
        self.page(20, section('Неизвестный автор.', author='1.', url=WORK + 'unknown') +
                  section('Ясная часть.') + 'Непонятный хвост.\n' +
                  section('> ## Внутренняя цитата\n> Слова автора.', author='Пётр Иванов', url=WORK + 'petr'))
        self.page(21, section('Ясная часть.') + section('Без атрибуции труда.', author='Ефрем Сирин', url=None))
        out, inv = self.run_cli(status=1)
        note = self.only_note(inv)
        self.assertEqual(self.payloads(out, note), ['> ## Внутренняя цитата\n> Слова автора.\n'.encode()])
        gaps = [(self.raw / g['page']).read_bytes()[slice(*g['span'])].decode() for g in inv['unresolved']]
        for text in ('Неизвестный автор.', 'Непонятный хвост.', 'Ясная часть.', 'Без атрибуции труда.'):
            self.assertTrue(any(text in gap for gap in gaps), gaps)

    def test_multiple_explicit_credits_and_nonboundary_links(self):
        first = section(LEMMA, 'Один [ссылка](https://azbyka.ru/otechnik/Avtor/inline/).\n\n* * *\n\nПервый конец.')
        second = section('Ст. 21 **Другое слово.**', 'Второй конец.', title='Труд II', url=WORK + 'second')
        self.page(20, first + second[second.index('\n') + 1:])
        out, inv = self.run_cli('Hebr.13:20')
        payloads = [p.decode() for n in inv['notes'] for p in self.payloads(out, n)]
        self.assertEqual(len(payloads), 2)
        self.assertTrue(any('* * *' in p and '/inline/' in p for p in payloads))
        self.assertTrue(any('Второй конец.' in p for p in payloads))

    def test_exact_verse_selection_missing_and_bad_page(self):
        self.page(20, section('Первый.'))
        self.page(21, section('Не читать.'))
        self.page(23, section('Не читать.'))
        self.page(1, section('Другая глава.'), chapter=14)
        bad = self.page(2, '', chapter=14)
        bad.write_bytes(bad.read_bytes().replace(b':2>', b':3>'))
        out, inv = self.run_cli('Hebr.13:20,22;Hebr.14:1-2', status=1)
        self.assertEqual([p['ref'] for p in inv['pages']], ['Hebr.13:20', 'Hebr.13:22', 'Hebr.14:1', 'Hebr.14:2'])
        self.assertCountEqual(self.payloads(out, self.only_note(inv)), ['Первый.\n'.encode(), 'Другая глава.\n'.encode()])
        self.assertEqual(len(inv['unresolved']), 2)

    def test_bad_pericope_or_existing_output_refused(self):
        for spec in ('Hebr.13', 'Hebr.13:21-20', 'Hebr.13:20-', 'Hebr.13:21,20', 'Hebr.13:20;Heb.13:20'):
            with self.subTest(spec=spec):
                self.run_cli(spec, status=2)
                self.assertFalse((self.root / 'out').exists())
        self.page(20, section('Текст.'))
        output, _ = self.run_cli('Hebr.13:20')
        inventory = (output / 'inventory.json').read_bytes()
        self.run_cli('Hebr.13:20', status=2)
        self.assertEqual((output / 'inventory.json').read_bytes(), inventory)
