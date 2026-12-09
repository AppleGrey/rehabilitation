"""离线回归：已答部位在多轮问诊、模型改写和会话恢复后不再复问。

运行：python -m unittest app.followup.tests.test_question_memory -v
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from .. import planner
from ..clients import kg_client, persistence
from ..llm import agenda_phraser, extractor, tree_builder
from ..llm.agenda_phraser import PhrasedQuestion
from ..llm.extractor import PerceptFact, PerceptResult
from ..models import Seed, Slot, StrategySession, StrategyTree, StrategyTreeNode
from ..policy import agenda, catalog, scoring
from ..policy.question_memory import is_redundant_question, question_topics


_model_phrase = agenda_phraser.phrase


def _template_phrase(session, item, *, recent_text="", clarify=False, trace=None):
    options = list(item.get("clarify_options") if clarify else item.get("options") or [])
    return PhrasedQuestion(
        question_text=("选一个最接近的就行：" if clarify else "") + item["question"],
        options=options,
        answer_type="single_choice" if clarify and options else item["answer_type"],
    )


def _question(events):
    return next(e["content"] for e in events if e.get("type") == "text")


class QuestionMemoryTests(unittest.TestCase):
    def setUp(self):
        patches = [
            patch.dict("os.environ", {"FOLLOWUP_MODE": "agenda"}),
            patch.object(persistence, "save_strategy_state", return_value=None),
            patch.object(persistence, "save_snapshot", return_value="snapshot"),
            patch.object(persistence, "save_question_event", return_value=None),
            patch.object(kg_client, "retrieve", return_value=""),
            patch.object(extractor, "make_json_llm", return_value=object()),
            patch.object(extractor, "consult_profile", return_value=SimpleNamespace(temperature=0.2)),
            patch.object(agenda_phraser, "phrase", side_effect=_template_phrase),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _agenda_session(self, *, location=None):
        session = StrategySession(
            session_id="question-memory",
            seed=Seed(body_region="膝关节", chief_complaint="上下楼疼", onset="三周",
                      pain_location=location),
        )
        planner._enter_agenda_phase(session)
        self.assertEqual(session.agenda["current"]["slot_id"], "agenda_redflag")
        return session

    def test_warmup_multi_turn_uses_history_and_retains_location(self):
        session, opening = planner.new_session("warmup-memory")
        responses = [
            ({"body_region": "膝关节", "chief_complaint": "疼",
              "pain_location": "右膝内侧", "next_question": "你现在是哪里疼？"}, "{}"),
            ({"onset": "三周", "next_question": "你哪个部位不舒服？"}, "{}"),
        ]
        with patch.object(extractor, "call_json_llm", side_effect=responses) as llm:
            first = planner.consult_turn(session, "右膝内侧疼", "右膝内侧疼")
            self.assertNotIn("哪里疼", _question(first))
            self.assertIn("多久", _question(first))
            planner.consult_turn(session, "三周了", "三周了")
        second_prompt = llm.call_args_list[1].args[2]
        self.assertIn(opening[0]["content"], second_prompt)
        self.assertIn("右膝内侧疼", second_prompt)
        self.assertIn(_question(first), second_prompt)
        self.assertIn("三周了", second_prompt)
        self.assertEqual(session.seed.body_region, "膝关节")
        self.assertEqual(session.seed.pain_location, "右膝内侧")
        self.assertEqual(session.slot("agenda_pain_location").status, "known")
        with patch.object(extractor, "perceive", return_value=PerceptResult()):
            planner.consult_turn(session, "都没有", "都没有")
        self.assertNotEqual(session.agenda["current"]["slot_id"], "agenda_pain_location")

    def test_precise_seed_covers_location_but_body_region_alone_does_not(self):
        precise = self._agenda_session(location="右膝内侧")
        self.assertEqual(agenda.find_item(precise, "agenda_pain_location")["status"], "covered")
        broad = self._agenda_session()
        self.assertEqual(agenda.find_item(broad, "agenda_pain_location")["status"], "missing")

    def test_volunteered_location_skipped_after_redflag_answer(self):
        session = self._agenda_session()
        percept = PerceptResult(facts=[
            PerceptFact(slot_id="agenda_pain_location", value="右膝内侧", evidence_span="右膝内侧"),
        ])
        with patch.object(extractor, "perceive", return_value=percept):
            planner.consult_turn(session, "都没有，疼在右膝内侧", "都没有，疼在右膝内侧")
        self.assertEqual(agenda.find_item(session, "agenda_pain_location")["status"], "covered")
        self.assertNotEqual(session.agenda["current"]["slot_id"], "agenda_pain_location")

    def test_restored_session_syncs_known_slots_before_selection(self):
        session = self._agenda_session()
        for sid, value in (("agenda_redflag", "都没有"), ("agenda_pain_location", "右膝内侧")):
            session.slot(sid).status = "known"
            session.slot(sid).value = value
        restored = StrategySession.model_validate(session.model_dump())
        self.assertEqual(agenda.pick_next(restored)["slot_id"], "agenda_aggravating")
        self.assertEqual(agenda.find_item(restored, "agenda_pain_location")["status"], "covered")
        self.assertEqual(agenda.covered_count(restored), (3, 9))

    def test_restored_old_agenda_metadata_uses_precise_seed_location(self):
        session = self._agenda_session(location="右膝内侧")
        item = agenda.find_item(session, "agenda_pain_location")
        item.pop("seed_fields", None)
        item["status"] = "missing"
        item["value"] = None
        slot = session.slot("agenda_pain_location")
        slot.status = "missing"
        slot.value = None
        restored = StrategySession.model_validate(session.model_dump())
        self.assertEqual(agenda.pick_next(restored)["slot_id"], "agenda_redflag")
        self.assertEqual(agenda.find_item(restored, "agenda_pain_location")["status"], "covered")
        self.assertEqual(restored.slot("agenda_pain_location").status, "known")
        self.assertEqual(restored.slot("agenda_pain_location").value, "右膝内侧")
        self.assertEqual(agenda.covered_count(restored), (2, 9))

    def test_bad_main_phrase_falls_back_to_selected_topic(self):
        session = self._agenda_session(location="右膝内侧")
        with patch.object(extractor, "perceive", return_value=PerceptResult()), \
                patch.object(agenda_phraser, "phrase", return_value=PhrasedQuestion(
                    question_text="你是哪个部位不舒服？", answer_type="free_text")):
            events = planner.consult_turn(session, "都没有", "都没有")
        self.assertEqual(session.agenda["current"]["slot_id"], "agenda_aggravating")
        self.assertEqual(_question(events), agenda.find_item(session, "agenda_aggravating")["question"])

    def test_known_body_adhoc_question_is_rejected(self):
        session = self._agenda_session()

        def bad_adhoc(s, item, **kwargs):
            return PhrasedQuestion(question_text=item["question"],
                                   answer_type=item["answer_type"], options=item["options"],
                                   ad_hoc="你现在主要哪里疼？", ad_hoc_answer_type="free_text")

        with patch.object(extractor, "perceive", return_value=PerceptResult()), \
                patch.object(agenda_phraser, "phrase", side_effect=bad_adhoc):
            planner.consult_turn(session, "都没有", "都没有")
        self.assertFalse(session.agenda["current"].get("is_adhoc", False))
        self.assertEqual(session.agenda["current"]["slot_id"], "agenda_pain_location")

    def test_uncertain_location_gets_one_guided_retry_then_moves_on(self):
        session = self._agenda_session()
        with patch.object(extractor, "perceive", return_value=PerceptResult()):
            planner.consult_turn(session, "都没有", "都没有")
            guided = planner.consult_turn(session, "不知道怎么描述，给一些选项", "不知道怎么描述，给一些选项")
            self.assertEqual(session.agenda["current"]["slot_id"], "agenda_pain_location")
            self.assertTrue(next(e["options"] for e in guided if e["type"] == "input_spec"))
            planner.consult_turn(session, "还是说不清", "还是说不清")
        self.assertEqual(session.slot("agenda_pain_location").status, "unknown")
        self.assertNotEqual(session.agenda["current"]["slot_id"], "agenda_pain_location")

    def test_redflag_positive_still_refers(self):
        session = self._agenda_session(location="右膝内侧")
        with patch.object(extractor, "perceive", return_value=PerceptResult()):
            events = planner.consult_turn(session, "卡住/伸不直", "卡住/伸不直")
        done = next(e for e in events if e["type"] == "done")
        self.assertEqual(done["outcome"], "refer")

    def test_empty_facts_do_not_erase_known_location(self):
        for empty in (None, "", []):
            with self.subTest(empty=empty):
                session = StrategySession(session_id="known-fact", slots=[
                    Slot(slot_id="agenda_pain_location", category="D", status="known", value="右膝内侧"),
                ])
                extractor.apply_facts(session, [PerceptFact(slot_id="agenda_pain_location", value=empty)])
                self.assertEqual(session.slot("agenda_pain_location").status, "known")
                self.assertEqual(session.slot("agenda_pain_location").value, "右膝内侧")

    def test_perception_receives_previous_question_and_recent_dialogue(self):
        session = self._agenda_session()
        previous = session.agenda["current"]["question"]
        session.transcript.extend([
            {"role": "assistant", "text": previous},
            {"role": "user", "text": "都没有，疼在右膝内侧"},
        ])
        with patch.object(extractor, "call_json_llm", return_value=({"facts": []}, "{}")) as llm:
            extractor.perceive(session, "都没有，疼在右膝内侧")
        prompt = llm.call_args.args[2]
        self.assertIn(previous, prompt)
        self.assertIn("都没有，疼在右膝内侧", prompt)
        self.assertIn("agenda_pain_location", prompt)
        self.assertIn("【上一问题】", prompt)
        self.assertIn("【近期对话】", prompt)

    def test_phraser_receives_known_location_beyond_first_eight_slots(self):
        session = StrategySession(session_id="phraser-memory", seed=Seed(body_region="膝关节"))
        session.slots = [
            Slot(slot_id=f"earlier_{i}", title=f"已知信息{i}", category="D", status="known", value=f"回答{i}")
            for i in range(10)
        ]
        session.slots.append(Slot(slot_id="agenda_pain_location", title="疼痛位置", category="D",
                                  status="known", value="右膝内侧"))
        session.asked_question_texts = ["膝盖具体哪个位置不舒服？"]
        session.transcript = [
            {"role": "assistant", "text": session.asked_question_texts[0]},
            {"role": "user", "text": "右膝内侧疼"},
        ]
        item = {"title": "加重与缓解", "question": "做什么的时候更疼？",
                "answer_type": "free_text", "options": []}
        with patch.object(agenda_phraser, "make_json_llm", return_value=object()), \
                patch.object(agenda_phraser, "consult_profile", return_value=SimpleNamespace(temperature=0.2)), \
                patch.object(agenda_phraser, "call_json_llm", return_value=(
                    {"question_text": item["question"], "answer_type": "free_text"}, "{}")) as llm:
            phrased = _model_phrase(session, item, recent_text="右膝内侧疼")
        self.assertEqual(phrased.question_text, item["question"])
        prompt = llm.call_args.args[2]
        self.assertIn("右膝内侧", prompt)
        self.assertIn("回答9", prompt)
        self.assertIn(session.asked_question_texts[0], prompt)
        self.assertIn("【近期对话】", prompt)
        self.assertIn("【已问问题】", prompt)

    def test_semantic_body_guard_preserves_new_information(self):
        session = StrategySession(session_id="semantic", seed=Seed(body_region="膝关节"))
        for text in ("你哪个部位疼？", "现在主要是哪里不舒服？", "疼痛发生在什么地方？",
                     "哪里不舒服，比如膝盖还是肩膀？", "哪一个部位疼？", "还是哪个部位疼？"):
            with self.subTest(text=text):
                self.assertTrue(is_redundant_question(session, text))
        for text in ("膝盖具体是内侧还是外侧疼？", "是左膝还是右膝疼？", "除了膝盖，脚踝也疼吗？",
                     "现在还是右膝盖疼吗？", "最近疼痛部位有变化吗？"):
            with self.subTest(text=text):
                self.assertFalse(is_redundant_question(session, text))
        session.seed.pain_location = "右膝内侧"
        self.assertFalse(is_redundant_question(session, "膝盖内侧疼更像酸胀还是刺痛？"))

    def test_body_examples_and_finer_localization_are_distinct_topics(self):
        session = StrategySession(session_id="body-examples", seed=Seed(body_region="膝关节"))
        for text in ("哪里不舒服，比如膝盖还是肩膀？", "哪个部位疼，是膝盖还是肩膀？",
                     "哪一个部位疼？", "哪一处疼？"):
            with self.subTest(text=text):
                self.assertIn("target_joint", question_topics(text))
                self.assertTrue(is_redundant_question(session, text))
        for text in ("膝盖具体是内侧还是外侧？", "膝盖具体是哪一个部位疼？",
                     "膝盖哪一处疼？", "是左膝还是右膝？"):
            with self.subTest(text=text):
                self.assertFalse(is_redundant_question(session, text))

    def test_known_precise_location_keeps_pain_character_and_change_questions(self):
        session = StrategySession(session_id="precise-boundaries", seed=Seed(
            body_region="膝关节", pain_location="右膝内侧"))
        for text in ("还是哪个部位疼？", "现在还是哪个部位疼？", "你是哪个部位疼？",
                     "疼痛发生在什么地方？", "膝盖具体是内侧还是外侧？"):
            with self.subTest(text=text):
                self.assertTrue(is_redundant_question(session, text))
        for text in ("膝盖内侧疼，是酸胀还是刺痛？", "除了膝盖，脚踝也疼吗？",
                     "现在还是右膝盖疼吗？", "最近疼痛的部位有变化吗？"):
            with self.subTest(text=text):
                self.assertFalse(is_redundant_question(session, text))

    def test_tree_selection_hard_excludes_resolved_or_asked_targets(self):
        for status in ("known", "unknown", "asked"):
            with self.subTest(status=status):
                session = StrategySession(session_id="tree-memory", seed=Seed(body_region="膝关节"))
                catalog.init_tree_slots(session)
                session.slots.append(Slot(slot_id="knee_location", category="D",
                                          status="missing" if status == "asked" else status,
                                          value="内侧" if status == "known" else None))
                if status == "asked":
                    session.asked_slot_ids.append("knee_location")
                duplicate = StrategyTreeNode(node_id="old", type="question", status="planned",
                                             question_text="请告诉我膝盖痛的位置？",
                                             target_slots=["knee_location"], required=True,
                                             intent="differential", answer_type="free_text")
                fresh = StrategyTreeNode(node_id="new", type="question", status="planned",
                                         question_text="走路时有没有打软腿？", target_slots=["giving_way"],
                                         intent="differential", answer_type="free_text")
                tree = StrategyTree(tree_id="tree", nodes=[duplicate, fresh], edges=[], horizon_k=3)
                self.assertEqual(scoring.pick_current_node(tree, session).node_id, "new")

    def test_rebuilt_tree_drops_known_body_synonym(self):
        session = StrategySession(session_id="rebuild", seed=Seed(body_region="膝关节"))
        catalog.init_tree_slots(session)
        tree = tree_builder._to_tree({
            "tree_nodes": [
                {"node_id": "repeat", "type": "question", "question_text": "现在主要哪里疼？",
                 "target_slots": ["new_body_id"], "intent": "differential", "answer_type": "free_text"},
                {"node_id": "fresh", "type": "question", "question_text": "下蹲时疼会加重吗？",
                 "target_slots": ["squat_trigger"], "intent": "differential", "answer_type": "free_text"},
            ], "tree_edges": [], "selected_question_id": "repeat",
        }, 3, "horizon_exhausted", session=session)
        self.assertIsNotNone(tree)
        self.assertEqual([n.node_id for n in tree.question_nodes()], ["fresh"])
        self.assertEqual(tree.selected_question_id, "fresh")


if __name__ == "__main__":
    unittest.main()
