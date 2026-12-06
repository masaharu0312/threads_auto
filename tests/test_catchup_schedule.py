"""消化枠の時刻・日別上限・翌日への持ち越し判定。外部APIは呼ばない。"""
import ast
import __future__
import datetime as dt
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
common = {}
for node in ast.parse((ROOT/'src/common.py').read_text()).body:
    if isinstance(node, ast.Assign) and any(getattr(t, 'id', '') in {'COLUMNS','SLOTS','EXTRA_SLOTS','POST_SLOTS'} for t in node.targets):
        exec(compile(ast.Module(body=[node], type_ignores=[]), '', 'exec', flags=__future__.annotations.compiler_flag), common)
JST = dt.timezone(dt.timedelta(hours=9))
col = common['COLUMNS'].index
scope = dict(common, dt=dt, JST=JST, col=col)
for node in ast.parse((ROOT/'src/post.py').read_text()).body:
    if isinstance(node, ast.FunctionDef) and node.name in {'extra_allowed','scheduled_at'}:
        exec(compile(ast.Module(body=[node], type_ignores=[]), '', 'exec', flags=__future__.annotations.compiler_flag), scope)

def row(slot, date='2026-12-07', posted=''):
    r = [''] * len(common['COLUMNS'])
    for k,v in {'日付':date,'枠':slot,'投稿日時':posted}.items(): r[col(k)] = v
    return r

class CatchupTests(unittest.TestCase):
    def test_generation_remains_three_slots(self):
        self.assertEqual(len(common['SLOTS']),3)
        self.assertEqual(len(common['POST_SLOTS']),5)
    def test_additional_times(self):
        self.assertEqual(scope['scheduled_at'](row('追加午前')).hour,10)
        self.assertEqual(scope['scheduled_at'](row('追加夕方')).hour,17)
    def test_two_per_day_limit(self):
        now=dt.datetime(2026,12,7,20,tzinfo=JST)
        rows=[(1,row('追加午前',posted='2026-12-07 10:05')),(2,row('追加夕方',posted='2026-12-07 17:05'))]
        self.assertFalse(scope['extra_allowed'](rows,now))
        self.assertTrue(scope['extra_allowed'](rows,now+dt.timedelta(days=1)))
    def test_no_burst_or_overnight(self):
        rows=[(1,row('追加午前',posted='2026-12-07 10:05'))]
        self.assertFalse(scope['extra_allowed'](rows,dt.datetime(2026,12,7,11,tzinfo=JST)))
        self.assertTrue(scope['extra_allowed'](rows,dt.datetime(2026,12,7,17,tzinfo=JST)))
        self.assertFalse(scope['extra_allowed']([],dt.datetime(2026,12,7,23,tzinfo=JST)))
    def test_regular_posts_do_not_use_extra_allowance(self):
        self.assertTrue(scope['extra_allowed']([(1,row('朝',posted='2026-12-07 08:01'))],dt.datetime(2026,12,7,10,tzinfo=JST)))

if __name__ == '__main__': unittest.main()
