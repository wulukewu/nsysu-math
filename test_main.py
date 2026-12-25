import unittest
from datetime import date

from main import (Announcement, ProblemPage, format_solution_message, format_taiwan_date, parse_semester,
                  parse_taiwan_date, select_files)

PAGE = ProblemPage(
    url='page',
    semester=(115, 1),
    questions={n: f'Q{n}' for n in range(1, 9)},
    solutions={n: f'S{n}' for n in range(1, 8) if n != 5},  # the solution of problem 5 is late
)


def select(text, file_urls=()):
    return select_files(Announcement(date(2026, 12, 25), text, text, list(file_urls)), PAGE)


# The texts are real announcements from the site
class SelectFilesTest(unittest.TestCase):
    def test_new_problem_comes_with_previous_solution(self):
        self.assertEqual(select('115學年度第  1 學期第8題題目已於本日公佈，請大家踴躍參與！'), (['Q8', 'S7'], []))
        self.assertEqual(select('115學年度第 1 學期第八題題目已於本日公佈，請大家踴躍參與！'), (['Q8', 'S7'], []))

    def test_no_previous_solution(self):
        self.assertEqual(select('115學年度第  1 學期第1題題目已於本日公佈，請大家踴躍參與！'), (['Q1'], []))
        self.assertEqual(select('115學年度第  1 學期第6題題目已於本日公佈，請大家踴躍參與！'), (['Q6'], []))

    def test_replaced_problem(self):
        text = ('各位同學、老師好：\n本期第五題經查與過往題目內容相近，經討論後決定更換題目，新題目已更新，請參閱最新版本。\n'
                '因為題目有所更動，本期第五題的繳交截止時間延後至 12 月 4 日（五）中午 12:00 整。')
        self.assertEqual(select(text), (['Q5'], []))
        self.assertEqual(select('115學年度第 1 學期第四題題目已於本日更改，請大家踴躍參與！'), (['Q4'], []))

    def test_corrected_solution(self):
        self.assertEqual(select('115學年度第 1 學期第三題解答更正！！'), (['S3'], []))

    def test_linked_file(self):
        self.assertEqual(select('115學年度第 1 學期得獎名單已公布', ['list.pdf', 'list.pdf']), (['list.pdf'], []))

    def test_unrelated_announcement(self):
        self.assertEqual(select('如有發生第一題題目連結無法正常，請先將瀏覽器的瀏覽紀錄清除後即可正常顯示！'), ([], []))

    def test_never_falls_back_to_another_file(self):
        self.assertEqual(select('115學年度第 1 學期第9題題目已於本日公佈，請大家踴躍參與！'), ([], ['第9題題目']))
        self.assertEqual(select('115學年度第 2 學期第1題題目已於本日公佈，請大家踴躍參與！'), ([], ['第1題題目']))


class ParseTest(unittest.TestCase):
    def test_date(self):
        self.assertEqual(parse_taiwan_date('115.12.25'), date(2026, 12, 25))
        self.assertEqual(parse_taiwan_date('113.6.18'), date(2024, 6, 18))
        self.assertIsNone(parse_taiwan_date('日期'))

    def test_semester(self):
        self.assertEqual(parse_semester('115學年度第一學期 成績'), (115, 1))

    def test_solution_message(self):
        self.assertEqual(format_taiwan_date(date(2027, 1, 8)), '116.01.08')
        self.assertEqual(format_solution_message(8, date(2027, 1, 8), (115, 1)), '116.01.08: 115學年度第 1 學期第8題解答已上傳')


if __name__ == '__main__':
    unittest.main()
