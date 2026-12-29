from unittest import TestCase

from apps.sales_reviews.rules import ReplyRule, decide_reply


class ReviewRulesTest(TestCase):
    def decide(self, **changes):
        params = dict(store_id=1, platform="shopee", stars=5, text="Great", replied=False,
                      auto_enabled=True, rules=[ReplyRule(1, "shopee", "Thanks")])
        return decide_reply(**{**params, **changes})

    def test_rating_defaults(self):
        for stars in range(1, 4):
            self.assertEqual(self.decide(stars=stars), ("manual", ""))
        self.assertEqual(self.decide(stars=4), ("confirm", "Thanks"))
        self.assertEqual(self.decide(text=""), ("confirm", "Thanks"))
        self.assertEqual(self.decide(text="Great!"), ("auto", "Thanks"))

    def test_disabled_or_already_replied(self):
        self.assertEqual(self.decide(auto_enabled=False), ("confirm", "Thanks"))
        self.assertEqual(self.decide(replied=True), ("skip", ""))
        self.assertEqual(self.decide(replied=None), ("skip", ""))

    def test_store_platform_and_star_isolation(self):
        for args in [dict(store_id=2), dict(platform="lazada"), dict(rules=[]),
                     dict(rules=[ReplyRule(1, "shopee", "Thanks", stars=(4,))])]:
            self.assertEqual(self.decide(**args), ("manual", ""))

    def test_priority_keywords_and_global_exclusions(self):
        rules = [ReplyRule(1, "shopee", "General", priority=10),
                 ReplyRule(1, "shopee", "Specific", priority=1, include=("great",), exclude=("late",))]
        self.assertEqual(self.decide(text="ＧＲＥＡＴ", rules=rules), ("auto", "Specific"))
        self.assertEqual(self.decide(text="Nice", rules=rules), ("auto", "General"))
        for text in ("great but LATE", "Great, need REFUND", "质量问题", "投诉", "broken"):
            self.assertEqual(self.decide(text=text, rules=rules), ("manual", ""))
