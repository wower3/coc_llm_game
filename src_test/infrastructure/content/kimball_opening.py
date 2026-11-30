"""Bind the confirmed Kimball review to the operator's actual room inputs."""

from hashlib import sha256
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from src_test.domain.game.capabilities import CashAccount, Minute
from src_test.domain.game.contracts import Contract, DefinitionID, RecordID
from src_test.domain.game.opening import OpeningCharacter, OpeningItem, OpeningSpec
from src_test.domain.game.room_state import Amount
from src_test.domain.scenario.models import ScenarioPackage
from src_test.domain.scenario.preparation import Digest, digest
from src_test.domain.scenario.releases import ConfirmationEvidence, ConfirmedScenario, HumanConfirmation
from .confirmed_scenario import load_confirmed_scenario


SCENARIO = "kimball_missing_books"
BASE_VERSION = "0.1.0-draft.1"
RULE_VERSION = "0.1.0-rules-draft.1"


class RuleConfirmation(Contract):
    schema_version: Literal["rule-opening-confirmation-1"]
    confirmation_id: RecordID
    scenario_id: Literal["kimball_missing_books"]
    base_version: Literal["0.1.0-draft.1"]
    base_content_sha256: Digest
    review_version: Literal["0.1.0-rules-draft.1"]
    proposal_sha256: Digest
    review_sha256: Digest
    scope: Literal["opening_and_integration"]
    reviewer_reference: RecordID
    confirmed_on: str
    evidence: ConfirmationEvidence


class KimballOpeningInputs(Contract):
    character: OpeningCharacter
    start_minute: Minute
    max_hp: Annotated[int, Field(strict=True, gt=0)]
    wallet_cents: Amount
    brawl: DefinitionID = "brawl"
    dodge: DefinitionID = "dodge"
    constitution: DefinitionID = "constitution"
    intelligence: DefinitionID = "intelligence"
    mythos_skill: DefinitionID = "mythos"
    handgun_item_id: RecordID | None = None
    handgun_skill: DefinitionID = "handgun"
    items: tuple[OpeningItem, ...] = ()
    additional_accounts: tuple[CashAccount, ...] = ()


def _confirmed_inputs(root: Path):
    base_dir = root / "scenarios/drafts" / SCENARIO / BASE_VERSION
    confirmations = root / "scenarios/confirmations" / SCENARIO
    manifest = base_dir / "review_manifest.json"
    base = load_confirmed_scenario(manifest, confirmations / f"{BASE_VERSION}.json", source_root=root)
    approval = RuleConfirmation.model_validate_json(
        (confirmations / f"{RULE_VERSION}.json").read_bytes())
    raw = (root / "scenarios/rule_proposals" / SCENARIO / "e005d.json").read_bytes()
    review = (root / "docs/施工样例/金博尔失踪与失窃案_完整规则_0.1.0-rules-draft.1_审核.md").read_bytes()
    if (sha256(raw).hexdigest(), sha256(review).hexdigest(), base.confirmation.package_content_sha256) != (
            approval.proposal_sha256, approval.review_sha256, approval.base_content_sha256):
        raise ValueError("rule review or approved content baseline changed")
    rules = json.loads(raw)
    if (rules["scenario_id"], rules["base_version"], rules["base_package_content_sha256"], rules["review_version"]) != (
            approval.scenario_id, approval.base_version, approval.base_content_sha256, approval.review_version):
        raise ValueError("rule review identity disagrees with confirmation")
    return base, approval, rules


def _sanity_causes(decisions):
    causes = []
    for entry in decisions["Q-05"]["cause_profiles"]:
        cause = dict(entry["cause"])
        if "loss_decision_id" in entry:
            decision = decisions[entry["loss_decision_id"]]
            if decision["event_id"] != entry["event_id"]:
                raise ValueError("SAN decision belongs to another event")
            cause["loss"] = decision["loss"]
        causes.append(cause)
    return causes


def _bound_definition(base, approval, rules):
    decisions = {item["issue_id"]: item for item in rules["sanity_decisions"]}
    data = base.definition.model_dump(mode="json")
    data["version"] = approval.review_version
    for key, proposed in (("entities", "proposed_entities"), ("events", "proposed_events"),
                          ("constraints", "proposed_order")):
        data[key].extend(rules[proposed])
    for event in data["events"]:
        description = event["description"].replace("完整规则仍待E-005。", "").replace(
            "尚未支持的可信数值能力交E-005；", "")
        if event["id"] == "event_combat_exchange":
            description = description.replace("该内容定义不声称完整可信战斗工具已具备。", "") + rules["combat_review"]["director_guidance"]
        elif event["id"] == "event_ghoul_crowd":
            description = description.replace("若实际时间与原文夜幕不同，保留歧义待裁定，不能偷偷跳过时间。", "") + rules["time_review"]["director_guidance"]
        elif event["id"] == "event_crowd_consequence":
            description = (description.replace("SAN成功时未给明确损失值", "SAN成功扣0")
                           .replace("相关空白列为发布阻塞问题，不能擅补数值。", "")
                           + decisions["Q-03"]["director_guidance"])
        event["description"] = description
    current_notes = [
        f"本局规则来自已确认审核稿 {approval.review_version}，提案 SHA-256 {approval.proposal_sha256}。"
        "四阶段保留自由调查。只把本局实际发生的证据提交为历史。警方寻人启事的发布者仍不确定。",
        rules["time_review"]["director_guidance"],
        rules["combat_review"]["director_guidance"],
        decisions["Q-03"]["director_guidance"],
        decisions["Q-05"]["director_guidance"],
    ]
    historical_notes = ("这是当前仓库13份TXT", "原文规则参数是准备材料", "警方寻人启事发布者、群体SAN")
    data["keeper_notes"] = current_notes + [n for n in data["keeper_notes"] if not n.startswith(historical_notes)]
    return ScenarioPackage.model_validate(data)


def load_kimball_rules(root: Path) -> tuple[ConfirmedScenario, dict]:
    base, approval, rules = _confirmed_inputs(root)
    definition = _bound_definition(base, approval, rules)
    stamp = HumanConfirmation(
        confirmation_id=approval.confirmation_id, scenario_id=approval.scenario_id,
        version=approval.review_version, package_content_sha256=digest(definition.model_dump(mode="json")),
        package_file_sha256=sha256((definition.model_dump_json(indent=2) + "\n").encode()).hexdigest(),
        source_files=base.confirmation.source_files, scope="full_scenario",
        reviewer_reference=approval.reviewer_reference, confirmed_on=approval.confirmed_on,
        evidence=approval.evidence, human_confirmed=True)
    return ConfirmedScenario(definition=definition, confirmation=stamp, sources=base.sources), rules


def build_kimball_opening(root: Path, inputs: KimballOpeningInputs) -> OpeningSpec:
    bundle, rules = load_kimball_rules(root)
    character = inputs.character
    if character.location_id not in (None, "location_house"):
        raise ValueError("Kimball opens in Thomas's house")
    character = character.model_copy(update={"location_id": "location_house"})
    combat = rules["combat_review"]
    firearm = None
    if inputs.handgun_item_id is not None:
        item = next((entry for entry in inputs.items if entry.instance_id == inputs.handgun_item_id), None)
        if (item is None or item.value.definition_id != combat["handgun"]["definition_id"]
                or item.value.quantity < 1
                or (item.value.holder.kind, item.value.holder.id) != ("character", character.character_id)):
            raise ValueError("bound handgun must already be held by the investigator")
        firearm = {"item_id": item.instance_id, "skill": inputs.handgun_skill, "damage": combat["handgun"]["damage"]}
    time = rules["time_review"]
    decisions = {item["issue_id"]: item for item in rules["sanity_decisions"]}
    fee = next(p["effect"] for p in rules["policies"] if p["effect"]["kind"] == "cash")
    entities = bundle.definition.entities
    return OpeningSpec.model_validate({
        "title": bundle.definition.title, "scenario_id": SCENARIO, "scenario_version": RULE_VERSION,
        "bundle_hash": bundle.bundle_hash, "phase_id": "phase_open_inquiry",
        "rationale": "调查员抵达托马斯的住所，受托调查。规则与本次开局按确认版本绑定。",
        "source_refs": ["ex_main_start"], "world": {"location_ids": [e.id for e in entities if e.kind == "location"]},
        "characters": [character], "items": inputs.items,
        "npcs": [{"instance_id": e.id, "source_refs": e.source_refs,
                  "value": {"definition_id": e.id, "name": e.name,
                            "location_id": "location_house" if e.id == "npc_thomas" else None}}
                 for e in entities if e.kind in ("character", "creature")],
        "gameplay": {
            "clock": {"start_minute": inputs.start_minute, **time["night_clock"]},
            "accounts": [
                {"id": "wallet", "holder": {"kind": "character", "id": character.character_id}, "cents": inputs.wallet_cents},
                {"id": fee["from_account"], "holder": {"kind": "npc", "id": "npc_thomas"}, "cents": fee["cents"]},
                *inputs.additional_accounts,
            ],
            "opportunities": [time["night_watch"]],
            "encounter": {
                "investigators": [{"character_id": character.character_id, "max_hp": inputs.max_hp,
                    "brawl": inputs.brawl, "dodge": inputs.dodge, "constitution": inputs.constitution,
                    "intelligence": inputs.intelligence}],
                "duels": [{"id": "douglas_duel", "character_id": character.character_id, "npc_id": "npc_douglas",
                    "firearm": firearm, "source_refs": combat["source_refs"], **combat["duel_parameters"]}],
                "sanity_causes": _sanity_causes(decisions),
            },
            "rewards": {"investigators": [{"character_id": character.character_id,
                "mythos_skill": inputs.mythos_skill, "wallet": "wallet"}], "policies": rules["policies"],
                "unavailable_conditions": rules["unavailable_conditions"]},
        },
    })
