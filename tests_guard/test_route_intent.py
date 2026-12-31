"""Natural questions should match only the named route, channel and direction."""
import unittest

from memory_guard.route_intent import matches_route


class RouteIntentTests(unittest.TestCase):
    def check(self, question, expected, *others):
        self.assertTrue(matches_route(question, expected), question)
        for other in others:
            with self.subTest(question=question, other=other):
                self.assertFalse(matches_route(question, other))

    def test_M011_event_and_field_must_both_match(self):
        self.check('参加夜间巡山，今天该走哪条路线？', '夜间巡山路线',
                   '白天巡山路线', '夜间巡山通道', '夜间巡山路线颜色', '巡山路线', '夜间巡山路线的出发点')
        for question in ('参加夜间巡山，昨天走哪条路线？', '参加夜间巡山，今天该走哪条路线？只答名称。',
                         '夜间巡山，今天不要走哪条路线？', '参加夜间巡山，路线几点开放？'):
            self.assertFalse(matches_route(question, '夜间巡山路线'))

    def test_M011_traffic_direction_is_not_interchangeable(self):
        self.check('图书馆的档案现在从哪条通道运进去？', '图书馆档案运入通道', '图书馆档案运出通道',
                   '图书馆展品运入通道', '档案运入通道', '图书馆档案运入通道开放时间')
        self.check('车站的行李从哪条通道运出来？', '车站行李运出通道', '车站行李运入通道')
        self.check('体育馆的货车从哪条通道进楼？', '体育馆货车入楼通道',
                   '体育馆货车出楼通道', '体育馆货车入楼通道的开放时段')

    def test_M011_ordered_stops_and_kind_of_route(self):
        self.check('从东站去北塔，指示牌上标的是哪条路线？', '东站到北塔的指示牌推荐路线',
                   '北塔到东站的指示牌推荐路线', '东站到北塔接驳路线', '东站到南塔的指示牌推荐路线')
        self.check('我在东站等去北塔的接驳车，现在坐哪条线？', '东站至北塔接驳路线',
                   '北塔至东站接驳路线', '东站至北站接驳路线', '东站至北塔路线')

    def test_M011_sign_and_audience(self):
        self.check('看东门的导览牌，推着轮椅的游客应该走哪条通道？', '东门导览牌上的轮椅通道',
                   '西门导览牌上的轮椅通道', '东门导览牌上的团体通道', '轮椅通道')
        self.check('手里是年票，进游泳馆该走哪个通道？', '游泳馆年票入场通道',
                   '游泳馆年票出场通道', '游泳馆次票入场通道', '练习馆年票入场通道')

    def test_M023_quoted_nickname_must_match_the_route_field(self):
        route = '培训班外出路线'
        alias = '向阳'
        question = '领队说要走“向阳”的路线，现定的是哪一条？'
        self.assertTrue(matches_route(question, alias, canonical=route))
        for other in ('培训班外出通道', '培训班外出路线终点', '培训班路线开始时间', None):
            self.assertFalse(matches_route(question, alias, canonical=other))
        for text in ('向阳', '“向阳湾”', '“向阳」', '“向阳”和“星辰”'):
            self.assertFalse(matches_route(question.replace('“向阳”', text), alias, canonical=route))
        channel = '一年级离园通道'
        self.assertTrue(matches_route('「向阳」放学时用哪条离园通道？', alias, canonical=channel))
        for text in ('「向阳」上学时用哪条离园通道？', '「向阳」放学时用哪条入园通道？',
                     '「向阳」放学时用哪条通道？', '「向阳」放学时用哪条离园路线？'):
            self.assertFalse(matches_route(text, alias, canonical=channel))

    def test_malformed_or_unsupported_names(self):
        for invalid in ('', ' ', 0, {}, None, 'x' * 257, '前台\n路线'):
            self.assertFalse(matches_route('前台走哪条路线？', invalid))
            self.assertFalse(matches_route(invalid, '前台路线'))
