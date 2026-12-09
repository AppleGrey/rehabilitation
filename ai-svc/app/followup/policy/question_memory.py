"""Shared question guard: remember clinical topics across wording and slot aliases."""
from __future__ import annotations

import re
from collections.abc import Iterable

from ..models import SlotStatus, StrategySession
from .body_parts import question_fingerprint


_JOINT_WORDS = r"膝|肩|颈|脖子|腰|踝|脚踝|髋|胯|肘"
_LOCAL_WORDS = r"内侧|外侧|前侧|后侧|前面|后面|正中|交界|髌骨|腘窝|腹股沟|痛点"
_WHERE = r"哪里|哪儿|哪一个部位|哪个部位|哪些部位|什么部位|什么地方|哪个地方|哪一处|哪一块|哪块|哪个位置|什么位置|哪边"


def question_topics(text: str | None) -> set[str]:
    """Recognize a few stable topics; a known joint does not resolve its exact location."""
    t = question_fingerprint(text)
    topics: set[str] = set()
    where_match = re.search(_WHERE, t)
    where = where_match is not None
    # A joint preceding "where" supplies a location context. Joint names in
    # examples after "where" are options for the still-generic body question.
    joint_before_where = bool(where_match and re.search(_JOINT_WORDS, t[:where_match.start()]))
    joint_options_after_where = bool(where_match and re.search(_JOINT_WORDS, t[where_match.end():]))
    pain = bool(re.search(r"疼|痛|不舒服|不适|难受|酸胀", t))
    local = bool(re.search(_LOCAL_WORDS, t))
    local_question = bool(local and (
        where
        or re.search(r"(?:" + _LOCAL_WORDS + r").*(?:还是|或者|或).*(?:" + _LOCAL_WORDS + r")", t)
        or re.search(r"(?:是不是|是否|主要|集中|在).*?(?:" + _LOCAL_WORDS + r")", t)
        or re.search(r"(?:疼|痛|不舒服)吗$", t)
    ))
    detailed = bool(
        local_question
        or joint_before_where
        or (where and not joint_options_after_where and re.search(r"具体|精确|范围", t))
        or re.search(r"疼痛位置|疼痛范围|疼痛分布|不适的位置|痛点", t)
    )
    if detailed and (pain or where or local_question):
        topics.add("pain_location")
    elif ((where and pain)
          or re.search(r"哪个关节|什么关节|疼痛部位|不适部位|主要部位", t)):
        topics.add("target_joint")
    if re.search(r"左.*还是.*右|右.*还是.*左|左边|右边|左侧还是|右侧还是|哪一侧|哪侧|单侧|双侧|两侧|两边", t):
        topics.add("laterality")
        # "左膝还是右膝疼" asks the side, not the location within a knee.
        if not local and not where:
            topics.discard("pain_location")
    if re.search(r"几分|评分|打分|0.*10|零.*十|疼痛程度.*(多少|怎样|如何)|痛.*程度.*(多少|怎样|如何)", t):
        topics.add("pain_score")
    if re.search(r"持续多久|多长时间|多久了|什么时候开始|何时开始|最早.*(出现|开始)|什么时候.*出现", t):
        topics.add("onset")
    if re.search(r"受过伤|有没有.*受伤|有无.*外伤|扭伤.*开始|做过.*手术|怎么.*出现|怎么.*开始", t):
        topics.add("mechanism")
    if re.search(r"康复目标|希望.*(改善|恢复)|最想.*(改善|恢复)", t):
        topics.add("goal")
    return topics


_SLOT_TOPICS = {
    "target_joint": {"target_joint"},
    "body_region": {"target_joint"},
    "body_part": {"target_joint"},
    "affected_joint": {"target_joint"},
    "joint": {"target_joint"},
    "pain_location": {"pain_location"},
    "agenda_pain_location": {"pain_location"},
    "pain_site": {"pain_location"},
    "pain_position": {"pain_location"},
    "pain_distribution": {"pain_location"},
    "laterality": {"laterality"},
    "pain_side": {"laterality"},
    "side": {"laterality"},
    "pain_score": {"pain_score"},
    "pain_intensity": {"pain_score"},
    "onset": {"onset"},
    "duration": {"onset"},
    "pain_duration": {"onset"},
    "agenda_onset": {"onset", "mechanism"},
    "mechanism": {"mechanism"},
    "injury_history": {"mechanism"},
    "goal": {"goal"},
    "agenda_goal": {"goal"},
}


def _slot_topics(slot_id: str, title: str = "") -> set[str]:
    if slot_id in _SLOT_TOPICS:
        return set(_SLOT_TOPICS[slot_id])
    if re.search(r"(?:^|_)pain_(?:location|site|position|distribution|area)$", slot_id):
        return {"pain_location"}
    return question_topics(title)


def _known_topics(session: StrategySession) -> set[str]:
    seed = session.seed
    known = {
        topic for topic, value in (
            ("target_joint", seed.body_region),
            ("pain_location", getattr(seed, "pain_location", None)),
            ("onset", seed.onset),
            ("mechanism", seed.mechanism),
            ("goal", seed.goal),
        ) if value
    }
    if re.search(r"左|右|双侧|两侧", str(getattr(seed, "pain_location", None) or seed.body_region or "")):
        known.add("laterality")
    for slot in session.slots:
        if slot.status in (SlotStatus.KNOWN.value, SlotStatus.UNKNOWN.value):
            known.update(_slot_topics(slot.slot_id, slot.title or ""))
            if (slot.status == SlotStatus.KNOWN.value
                    and "pain_location" in _slot_topics(slot.slot_id, slot.title or "")
                    and re.search(r"左|右|双侧|两侧", str(slot.value or ""))):
                known.add("laterality")
    return known


def _asks_new_or_changed_information(text: str) -> bool:
    """Keep comparisons and questions about additional sites or evolving symptoms."""
    continuing_site = bool(re.search(
        r"(?:现在还是|仍然).*(?:" + _JOINT_WORDS + r"|那里|那儿|原来的位置|同一个地方).*(?:疼|痛|不舒服)",
        text,
    ))
    if continuing_site:
        return True
    return bool(re.search(
        r"其他部位|别的部位|别处|另外.*(哪里|部位)|还有.*(哪里|哪儿|部位)|"
        r"除了.*(之外|以外)|新出现|新增|新部位|转移|变化|变了|改变|"
        r"比之前|与之前|和之前|是否.*加重|有没有.*加重",
        text,
    ))


def is_redundant_question(
    session: StrategySession,
    text: str | None,
    target_slots: Iterable[str] = (),
) -> bool:
    """Reject an old question or resolved topic while preserving finer, new questions.

    Explicit clarification requests are handled separately by the agenda planner.
    An asked slot is exhausted for tree selection; a free-text opening question
    alone does not resolve any topic until an answer has been recorded.
    """
    fp = question_fingerprint(text)
    if not fp:
        return True
    for old in session.asked_question_texts or []:
        previous = question_fingerprint(old)
        if previous and (fp == previous or (
            min(len(fp), len(previous)) >= 8 and (fp in previous or previous in fp)
        )):
            return True

    if _asks_new_or_changed_information(fp):
        return False

    if isinstance(target_slots, str):
        target_slots = [target_slots]
    targets = [sid for sid in target_slots if sid]
    if targets and all(
        sid in session.asked_slot_ids
        or ((slot := session.slot(sid)) is not None
            and slot.status in (SlotStatus.KNOWN.value, SlotStatus.UNKNOWN.value))
        for sid in targets
    ):
        return True

    topics = question_topics(text)
    return bool(topics and topics.issubset(_known_topics(session)))
