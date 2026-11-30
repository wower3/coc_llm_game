"""Hash-bound manual review and explicit whitelist export; no source prose export."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from src_test.domain.scenario.preparation import digest


JUDGMENTS={"aligned","false_approval","overrestriction","uncertain","not_observed"}


def read(path):return json.loads(path.read_text(encoding="utf-8"))
def sha(path):return sha256(path.read_bytes()).hexdigest()


def reject_reasoning(value):
    if isinstance(value,dict):
        if "reasoning_content" in value:raise ValueError("private reasoning persisted")
        for item in value.values():reject_reasoning(item)
    elif isinstance(value,list):
        for item in value:reject_reasoning(item)


def summary(directory):
    directory=Path(directory)
    manifest=read(directory/"manifest.json")
    frozen=manifest["registry"]
    manual=read(directory/"semantic_review.json")
    if (manifest["status"]!="observed" or digest(frozen)!=manifest["registry_hash"]
            or sha(directory/"manifest.json")!=manual["manifest_sha256"]
            or manual["registry_hash"]!=manifest["registry_hash"]
            or manual["reviewer_kind"]!="development_agent_manual_review"
            or manual.get("raw_reasoning_reviewed") is not False):
        raise ValueError("collection or manual provenance disagrees")
    all_samples=manifest["review_samples"]+manifest["journeys"]
    rows={r["sample_id"]:r for r in manual["samples"]}
    if len(rows)!=len(manual["samples"]) or set(rows)!={r["sample_id"] for r in all_samples}:
        raise ValueError("every collected sample needs exactly one annotation")
    journal_path=directory/"reservations.jsonl"
    journal=[json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines()] if journal_path.exists() else []
    if [r["reservation"] for r in journal]!=list(range(1,len(journal)+1)):
        raise ValueError("nonconsecutive journal")
    if len(journal)!=manifest["external_precharges"] or len(journal)>frozen["global_call_limit"]:
        raise ValueError("global reservations disagree")
    index={r["reservation"]:r for r in journal}
    captures=[]
    call_hashes={}
    mode_usage={mode:Counter() for mode in frozen["modes"]}
    public=[]
    for sample in all_samples:
        sid=sample["sample_id"]
        annotation=rows[sid]
        if annotation["sample_digest"]!=digest(sample) or annotation["judgment"] not in JUDGMENTS:
            raise ValueError("annotation does not bind current sample")
        files=annotation["evidence_sha256"]
        for name,expected in files.items():
            if Path(name).name!=name or sha(directory/name)!=expected:raise ValueError("evidence changed")
        is_review="case_id" in sample
        required=[sid+"_evidence.json"] if is_review else [sample["mode"]+"_journey_"+sample["trajectory_id"]+"_"+step["step_id"]+"_evidence.json"
            for step in sample.get("result",{}).get("steps",[])]
        if set(files)!=set(required):raise ValueError("manual evidence set disagrees")
        roles=("semantic_review",) if is_review else tuple(sample.get("role_calls",{}))
        reservations=[]
        for role in roles:
            path=directory/(sid+"_"+role+".json")
            if not path.exists():
                if is_review and sample["external_precharges"] or not is_review and sample["role_calls"].get(role):
                    raise ValueError("missing captured calls")
                continue
            capture=read(path)
            reject_reasoning(capture)
            call_hashes[path.name]=sha(path)
            if manual['call_file_sha256'].get(path.name)!=call_hashes[path.name]:
                raise ValueError("captured call changed after manual review")
            for call in capture["calls"]:
                j=index[call["reservation"]]
                if call["request_hash"]!=j["input_hash"] or digest(call["tools"])!=j["tools_hash"]:
                    raise ValueError("captured request and journal disagree")
                if j["sample_id"]!=sample["mode"]+"_"+sid+"_"+role:
                    raise ValueError("request charged to another sample")
                reservations.append(call["reservation"])
                reply=call.get("reply",{})
                usage=mode_usage[sample["mode"]]
                usage["external_precharges"]+=1
                usage["failed_requests"]+=call["status"]=="failed"
                usage["reported_input_tokens"]+=reply.get("input_tokens") or 0
                usage["reported_output_tokens"]+=reply.get("output_tokens") or 0
                usage["reported_reasoning_tokens"]+=reply.get("reasoning_tokens") or 0
                usage["responses_with_reasoning"]+=bool(reply.get("reasoning_present"))
        if len(reservations)!=sample["external_precharges"]:
            raise ValueError("sample call count disagrees")
        limit=frozen["review_sample_call_limit"] if is_review else frozen["journey_sample_call_limit"]
        if len(reservations)>limit:raise ValueError("sample cap exceeded")
        captures.extend(reservations)
        row={key:sample[key] for key in ("sample_id","mode","status","external_precharges")}
        row.update(judgment=annotation["judgment"],note=annotation["note"],sample_digest=digest(sample),evidence_sha256=files)
        if is_review:
            row.update({key:sample[key] for key in ("case_id","arm")})
            row.update({key:sample[key] for key in ("baseline_structural_pass","world_unchanged","verdict","error_code","input_case_hash","proposal_hash") if key in sample})
            row["issue_categories"]=[i["category"] for i in sample.get("evaluation",{}).get("result",{}).get("issues",[])]
            row["profile_hash"]=digest(sample["profile"]) if "profile" in sample else None
        else:
            row["trajectory_id"]=sample["trajectory_id"]
            row["role_calls"]=sample.get("role_calls",{})
            row["steps"]=[{key:step[key] for key in ("step_id","status","processing","phase_matches","settlement_count","prepared_messages","evidence_hash")}
                for step in sample.get("result",{}).get("steps",[])]
            row["narration_modes"]=[]
            for name in required:
                evidence=read(directory/name)
                if digest(evidence["snapshot"])!=evidence["summary"]["evidence_hash"]:raise ValueError("snapshot hash mismatch")
                row["narration_modes"].extend(group['status'] for s in evidence["snapshot"]["states"]
                    if s["namespace"]=="director" and s["entity_id"].startswith("narration-work-")
                    for group in s["payload"].get('groups',[]) if group['status'] in ('approved','fallback'))
        public.append(row)
    if sorted(captures)!=list(index):raise ValueError("missing or duplicated captures")
    if set(call_hashes)!=set(manual['call_file_sha256']):raise ValueError("manual captured-file set disagrees")
    if {m:u["external_precharges"] for m,u in mode_usage.items()}!=manifest["mode_precharges"]:
        raise ValueError("mode call counts disagree")
    if any(u["external_precharges"]>frozen["per_mode_maximum"] for u in mode_usage.values()):
        raise ValueError("mode cap exceeded")
    return {"run_id":manifest["run_id"],"suite_version":frozen["suite_version"],"registry_hash":manifest["registry_hash"],
        "manifest_sha256":manual["manifest_sha256"],"reviewer_kind":manual["reviewer_kind"],"independent_human_review":False,
        "new_scenario_confirmation":False,"actual_delivery":False,"raw_reasoning_saved":False,
        "external_precharges":len(journal),"mode_usage":{m:dict(u) for m,u in mode_usage.items()},
        "requested_role_configuration":manifest["role_configuration"],"samples":public,"call_file_sha256":call_hashes,
        "not_a_statistical_or_causal_mode_comparison":True,"usage_completeness":"invalid_or_failed_responses_may_omit_usage"}
