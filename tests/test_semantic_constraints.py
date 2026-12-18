import unittest
from utils.semantic_constraints import semantic_constraint_issues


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
