import unittest
from utils.semantic_constraints import gameplay_facts, gameplay_issues, semantic_constraint_issues, validate_gameplay


class GameplayTriggerTests(unittest.TestCase):
    def test_ambiguous_or_obsolete_clauses_do_not_become_mandatory_facts(self):
        for fact, source, target in [
            ('siege', '参与攻城，只有攻克城池才能获得勋章', 'Win sieges to earn medals.'),
            ('siege', '参与攻城可获得奖章吗？', 'Win sieges to earn medals?'),
            ('claim_period', '每日领奖一次的限制已改为每周一次', 'One claim per week instead of one per day.'),
            ('payout', '剩余奖励一次性发放的规则已改为逐一发放', 'Remaining rewards are issued one at a time.'),
            ('price', '半价购买资格已失效', 'Half-price offer expired.'),
            ('price', '首次半价订阅，续订按标准价收费', 'Subscribe for ½ price, then renew at full price.'),
            ('draw_order', '抽奖前选择奖励池，抽奖后选择奖励', 'After spinning, choose a prize from your preselected pool.'),
            ('draw_order', '抽奖前选择奖励类型', 'After spinning, choose a prize in that category.'),
            ('chance', '有机会获得宝石，每次都会获得金币', "You may win gems. You're guaranteed to get coins."),
        ]:
            with self.subTest(source=source):
                self.assertNotIn(fact, gameplay_facts(source))
                self.assertFalse(gameplay_issues(source, target, 'EN'))

    def test_scope_matches_the_action_not_other_qualifiers(self):
        for source, target in [
            ('每单额外积分，每天最多100积分', 'Bonus points on all orders. Max 100 points per day.'),
            ('每单额外积分，每日上限100积分', 'Bonus points/order. Max 100 points per day.'),
            ('每单额外积分，每天最多100积分', 'Bonus points per completed order, up to 100 points per day.'),
            ('完成任务可得金币，先接任务再交任务', 'Accept quests to earn coins when you turn them in.'),
            ('完成订单可得代币', 'Accept orders to get tokens after delivery.'),
            ('半价购买', 'Buy for ½ price, not at full price.'),
            ('剩余奖励一次性发放', 'Remaining rewards are granted one by one no longer.'),
        ]:
            with self.subTest(source=source, target=target):
                self.assertFalse(gameplay_issues(source, target, 'en'))
        for source, target in [
            ('每日领奖一次，取消领取不消耗次数', "One claim per week. Canceled claims don't count."),
            ('半价购买礼包（1/2）', 'Buy the pack at full price (1/2).'),
            ('完成任务可得金币，每日一次', 'Accept quests to earn coins once a day.'),
            ('有机会获得宝石、金币', "You're guaranteed to get gems and coins."),
            ('参与攻城战即可获得勋章', 'Win sieges to earn medals.'),
            ('抽奖前选择目标奖励（必选）', 'After spinning, choose your prize.'),
            ('剩余奖励一次性发放至邮箱', 'Remaining rewards are issued one at a time.'),
            ('参与攻城和大地图攻打丧尸获得贡献度', 'Earn contribution by winning sieges and fighting zombies.'),
            ('每人每日成功领奖 1 次 · 输入错误无消耗', 'One successful claim per player per week.'),
            ('每轮抽奖前，先从备选奖励中选择一项作为本轮目标奖励。', 'After spinning, choose your prize.'),
            ('完成任务可得金币', 'Accept quests to earn coins.'),
        ]:
            with self.subTest(source=source):
                self.assertTrue(gameplay_issues(source, target, 'en'))

    def test_exchange_cost_needs_a_directional_verb(self):
        source = '选择未拥有的卡牌并用万能卡兑换'
        for lang, good, bad in [
            ('pt', 'Escolhe e recebe uma carta em falta por um jóquer.', 'Troca uma carta em falta por um jóquer.'),
            ('pt', 'Não troques uma carta em falta por um jóquer.', 'Troca uma carta em falta por um jóquer no álbum.'),
            ('es', 'Recibe una carta que te falte por un comodín.', 'Cambia una carta que te falte por un comodín.'),
            ('fr', 'Obtiens une carte manquante contre un joker.', 'Échange une carte manquante contre un joker.'),
            ('de', 'Erhalte eine fehlende Karte gegen einen Joker.', 'Tausche eine fehlende Karte gegen einen Joker.'),
        ]:
            with self.subTest(lang=lang):
                self.assertFalse(gameplay_issues(source, good, lang))
                self.assertEqual(gameplay_issues(source, bad, lang)[0][0], 'semantic_exchange_direction_changed')

    def test_contrary_action_and_valid_paraphrase(self):
        for source, lang, bad, good in [
            ('完成订单，领取代币', 'en', 'Accept orders to get tokens.', 'Earn tokens by filling orders.'),
            ('完成任务可获得徽章', 'es', 'Acepta misiones para ganar insignias.', 'Termina misiones y gana insignias.'),
            ('每笔订单可得更多积分', 'en', 'More points per day!', 'More points for each order!'),
            ('每单额外积分', 'de', 'Bonuspunkte nur bei der ersten Bestellung', 'Bonuspunkte je Bestellung'),
            ('参与攻城可获得奖章', 'en', 'Earn medals by winning sieges.', 'Win medals by taking part in sieges.'),
            ('抽奖前选择目标奖励', 'en', 'After spinning, pick your prize.', 'Pick a prize, then spin.'),
            ('抽奖前从三种奖励中选取一项', 'en', 'After the first draw, choose a reward.', 'Pick before drawing.'),
            ('每日可领奖一次', 'en', 'One claim per week.', 'Claim once a day.'),
            ('此技能不可与其它技能同时生效', 'fr', "La compétence peut prendre effet en même temps que les autres.",
             "La compétence ne s'active pas en même temps que les autres."),
            ('本技能不能与其他技能同时生效', 'fr', "Cette compétence peut être active en même temps que les autres.",
             "Cette compétence et les autres s'excluent mutuellement."),
            ('剩余奖励一次性发放', 'en', 'Remaining rewards are issued one at a time.', 'Get the rest in one go.'),
        ]:
            with self.subTest(source=source, lang=lang):
                self.assertTrue(gameplay_facts(source))
                self.assertEqual([kind for kind, _ in gameplay_issues(source, bad, lang)],
                                 ['semantic_action_condition_missing'])
                self.assertFalse(semantic_constraint_issues(source, good, lang))

    def test_chance_is_not_a_promise(self):
        source = '通关后有机会获得<color=red>宝石</color>'
        self.assertIn('chance', gameplay_facts(source))
        for bad in ('Clear the stage to guarantee you win a gem.', 'You are guaranteed to get a gem.'):
            with self.assertRaisesRegex(ValueError, 'semantic_reward_guarantee_changed'):
                validate_gameplay({'cn': source}, 'EN', bad)
            validate_gameplay({'cn': source, 'source_mode': 'en'}, 'EN', bad)
            self.assertFalse(semantic_constraint_issues(source, bad, 'en', primary_en='Gem guaranteed'))
        for good in ('A gem may drop.', 'You are not guaranteed to get a gem.',
                     'A chance to win!', 'You are guaranteed to get a chance to win a gem.'):
            self.assertFalse(gameplay_issues(source, good, 'en'))

    def test_exchange_links_payment_to_selected_card(self):
        source = '选择未拥有的卡牌并用万能卡兑换。'
        self.assertIn('receive', gameplay_facts(source))
        bad = 'Escolhe uma carta em falta e troca-a por um curinga.'
        self.assertEqual(gameplay_issues(source, bad, 'pt-PT')[0][0], 'semantic_exchange_direction_changed')
        for good in ('Escolhe uma carta em falta e dá um jóquer em troca.',
                     'Podes trocar um curinga por qualquer carta em falta.'):
            self.assertFalse(gameplay_issues(source, good, 'pt-PT'))

    def test_same_words_in_a_different_role_are_not_conflicts(self):
        for source, target, lang in [
            ('参与攻城可获得奖章', 'You need not earn medals by winning sieges. Just join.', 'en'),
            ('参与攻城并获胜可获得奖章', 'Earn medals by winning sieges.', 'en'),
            ('参与攻城可获得奖章', 'Winning sieges is optional.', 'en'),
            ('参与攻城可获得奖章', 'Earn medals not by winning sieges, but by taking part.', 'en'),
            ('每个订单获得的积分翻倍', 'Double points per order, up to ten orders per day.', 'en'),
            ('每单额外积分', 'Bonuspunkte nicht nur bei der ersten Bestellung', 'de'),
            ('抽奖前选择奖励', 'After spinning, claim the prize you chose before spinning.', 'en'),
            ('抽奖后选择奖励', 'After spinning, select your reward.', 'en'),
            ('抽奖前不能选择奖励', 'After spinning, choose a prize.', 'en'),
            ('抽奖前选择目标奖励', 'After spinning, pick the prize for the next round.', 'en'),
            ('每日可领奖一次', 'One claim per day, seven per week.', 'en'),
            ('该技能无法与其他技能同时生效', "Cette compétence ne peut pas faire effet en même temps que les autres.", 'fr'),
            ('剩余奖励一次性发放', 'Remaining rewards arrive together. Spend them one at a time.', 'en'),
            ('完成订单可得积分', 'Accept orders to start. Finish each for points.', 'en'),
            ('完成订单可得积分', 'Accept orders to earn points upon completion.', 'en'),
            ('完成任务可得积分', 'Acepta misiones para ganar puntos al completarlas.', 'es'),
            ('必得一次抽奖机会', 'You are guaranteed to get a spin.', 'en'),
        ]:
            with self.subTest(target=target):
                self.assertFalse(gameplay_issues(source, target, lang))


class SemanticConstraintTests(unittest.TestCase):
    def test_reload_time_is_a_stat_not_an_attack_trigger(self):
        self.assertEqual(semantic_constraint_issues('速射塔攻击换弹时间-[v0]秒','Turret ATK reload time -[v0]s','EN'),[])

    def test_attack_condition_survives_plural_and_each_attack_wording(self):
        self.assertEqual(semantic_constraint_issues('攻击满血目标时必定暴击','Los ataques contra objetivos con la vida al máximo siempre son críticos','ES'),[])
        self.assertEqual(semantic_constraint_issues('攻击满血目标时必定暴击','Ataques contra alvos com Vida cheia sempre são críticos','PT'),[])
        self.assertEqual(semantic_constraint_issues('每次攻击时造成伤害\n攻击时提升攻击力','A cada ataque, causa dano\nDurante o combate, ganha ATQ ao atacar','PT'),[])
        self.assertIn('semantic_action_condition_missing',{x for x,_ in semantic_constraint_issues('每次攻击时造成伤害','Durante o combate, causa dano','PT')})

    def test_restrictions_allow_matching_nominal_and_prerequisite_forms(self):
        self.assertEqual(semantic_constraint_issues('禁止血量','Vida bloqueada','ES'),[])
        self.assertEqual(semantic_constraint_issues('最终禁止血量','Final Forbidden HP Limit','EN'),[])
        self.assertEqual(semantic_constraint_issues('未通关第一关不能扫荡','You must clear Stage 1 before you can Raid','EN'),[])
        self.assertEqual(semantic_constraint_issues('体力不足无法助战','Vigor insuficiente para prestar assistência','PT'),[])
        self.assertEqual(semantic_constraint_issues('不相邻无法前往','Can only travel to adjacent areas','EN'),[])
        self.assertIn('semantic_negation_missing',{x for x,_ in semantic_constraint_issues('无法助战','Pode prestar assistência','PT')})

    def test_number_belongs_to_entity(self):
        for lang,target in [('EN','Hero ATK increases by 2% when defending the Base'),('ES','El ATQ del héroe aumenta un 2% al defender la base'),('PT','O ATQ do herói aumenta 2% ao defender a base')]:
            with self.subTest(lang=lang):
                self.assertIn('semantic_entity_number_missing',{x for x,_ in semantic_constraint_issues('编队2英雄防守基地时攻击力提升',target,lang)})

    def test_valid_arabic_roman_and_inflection(self):
        for lang,target in [('EN','Formation II heroes gain ATK when attacking an enemy Base'),('ES','El ATQ de los héroes de la Formación 2 aumenta al atacar una base enemiga'),('PT','O ATQ dos heróis da Formação 2 aumenta ao atacar uma base inimiga')]:
            self.assertEqual(semantic_constraint_issues('编队2英雄攻击敌方基地时攻击力提升',target,lang),[])

    def test_action_and_enemy_are_independent(self):
        source='编队2英雄攻击敌方基地时攻击力提升'
        actual={x for x,_ in semantic_constraint_issues(source,'El ATQ del héroe aumenta al defender la base','ES')}
        self.assertEqual(actual,{'semantic_entity_number_missing','semantic_action_condition_missing','semantic_enemy_scope_missing'})
        self.assertEqual({x for x,_ in semantic_constraint_issues(source,'El ATQ de la Formación 2 aumenta al atacar la base','ES')},{'semantic_enemy_scope_missing'})

    def test_attack_stat_cannot_satisfy_attack_condition(self):
        self.assertIn('semantic_action_condition_missing',{x for x,_ in semantic_constraint_issues('攻击敌方基地时攻击力提升','Attack increases when defending an enemy Base','EN')})

    def test_negation_and_dual_conditions(self):
        self.assertIn('semantic_negation_missing',{x for x,_ in semantic_constraint_issues('无法迁移基地','Puedes trasladar la base','ES')})
        self.assertEqual(semantic_constraint_issues('无法迁移基地','No puedes trasladar la base','ES'),[])
        self.assertEqual(semantic_constraint_issues('攻击时提升攻击力，防守时提升防御力','Gains ATK when attacking and DEF when defending','EN'),[])
