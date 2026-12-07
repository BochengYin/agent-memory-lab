"""Passive, separately versioned observation of Claude's paired native input.

The existing Messages timing adapter remains unconditioned. This derivative
only observes an original user text block; it never edits an envelope. A local
HTTPS write callback proves proxy egress, not upstream receipt or model use.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
import hashlib
import json
from pathlib import PurePosixPath
import re

from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import (
    BASE_SUFFIX, CLIENT_ID, context_text, is_claude_lesson_profile,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import (
    ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec,
)
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram

SCHEMA = "rsi-memory-v1.claude-lesson-messages-observation/v3"
DELIVERY_CHANNEL = "native_argument_messages_observed"
CACHE_COMPARISON_POLICY = "claude2185-user-text-ephemeral-ttl-cache-v1"
EVIDENCE_CONTAINER_PATH = "/tmp/aml-claude-lesson-messages.json"
OBSERVER_MARKER = "// aml-claude-lesson-messages-observer-v3\n"
MAX_SOURCE_BYTES = 130000  # Below Linux's 131072-byte individual argv limit.
ERRORS = frozenset({"messages_shape_invalid", "first_native_input_missing", "native_input_ambiguous",
    "context_occurrences_invalid", "history_anchor_changed", "observer_exception",
    "request_limit_exceeded", "commit_repeated", "response_started_repeated", "close_repeated",
    "upstream_not_forwarded", "upstream_write_failed", "response_incomplete", "observer_persistence_failed",
    "cache_metadata_shape_invalid"})
EVIDENCE_FIELDS = frozenset({"schema_version", "client_id", "delivery_channel", "operation_id",
    "assigned", "body_sha256", "body_bytes", "context_sha256", "context_bytes",
    "base_suffix_sha256", "base_suffix_bytes", "status", "error", "exposed",
    "observed_request_count", "prepared_request_count", "committed_request_count",
    "response_started_count", "response_completed_count", "closed_request_count",
    "pending_request_count", "first_inference_sequence", "first_committed_sequence",
    "native_input_sha256", "native_input_bytes", "base_input_sha256", "base_input_bytes",
    "public_input_sha256", "public_input_bytes", "anchor_message_index", "anchor_block_index",
    "anchor_content_kind", "anchor_text_sha256", "anchor_block_sha256", "history_prefix_sha256",
    "history_prefix_message_count", "history_anchor_checks", "context_occurrences",
    "application_status", "gateway_injection_count", "anchor_comparison_policy", "last_anchor_block_sha256",
    "last_history_prefix_sha256", "stable_anchor_block_sha256", "stable_history_prefix_sha256",
    "first_cache_metadata_sha256", "last_cache_metadata_sha256", "cache_metadata_change_count",
    "raw_anchor_block_change_count", "raw_history_prefix_change_count", "first_recognized_cache_counts",
    "last_recognized_cache_counts", "recognized_cache_counts", "unsupported_cache_shape"})
CACHE_FORMS = frozenset({"ephemeral_default", "ephemeral_5m", "ephemeral_1h"})
VALUE_KINDS = frozenset({"null", "array", "object", "string", "number", "boolean"})


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hex(value) -> bool:
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _cache_counts(value, maximum: int) -> bool:
    return (type(value) is dict and set(value) == CACHE_FORMS
            and all(type(n) is int and 0 <= n <= maximum for n in value.values()))


def _unsupported_shape(value) -> bool:
    if type(value) is not dict or set(value) != {"request_sequence", "message_index", "block_index", "value_kind",
            "value_sha256", "value_json_bytes", "object_key_count", "key_descriptors", "key_descriptors_truncated"}:
        return False
    if (type(value["request_sequence"]) is not int or not 1 <= value["request_sequence"] <= 101
            or any(type(value[k]) is not int or not 0 <= value[k] <= 1000000 for k in ("message_index", "block_index"))
            or type(value["value_kind"]) is not str or value["value_kind"] not in VALUE_KINDS or not _hex(value["value_sha256"])
            or type(value["value_json_bytes"]) is not int or not 1 <= value["value_json_bytes"] <= 16777216
            or type(value["key_descriptors"]) is not list or len(value["key_descriptors"]) > 8
            or type(value["key_descriptors_truncated"]) is not bool):
        return False
    count = value["object_key_count"]
    if value["value_kind"] == "object":
        if (type(count) is not int or not 0 <= count <= 1000000
                or len(value["key_descriptors"]) != min(count, 8)
                or value["key_descriptors_truncated"] is not (count > 8)):
            return False
    elif count is not None or value["key_descriptors"] != [] or value["key_descriptors_truncated"] is not False:
        return False
    for key in value["key_descriptors"]:
        if (type(key) is not dict or set(key) != {"known_name", "name_sha256", "name_bytes", "value_kind", "recognized_value", "value_sha256"}
                or key["known_name"] not in (None, "type", "ttl") or not _hex(key["name_sha256"])
                or type(key["name_bytes"]) is not int or not 0 <= key["name_bytes"] <= 16777216
                or type(key["value_kind"]) is not str or key["value_kind"] not in VALUE_KINDS or not _hex(key["value_sha256"])):
            return False
        known = key["known_name"]
        allowed = (None, "ephemeral") if known == "type" else (None, "5m", "1h") if known == "ttl" else (None,)
        if (key["recognized_value"] not in allowed or known is not None and (
                key["name_sha256"] != _sha(known) or key["name_bytes"] != len(known.encode()))
                or key["recognized_value"] is not None and (key["value_kind"] != "string"
                    or key["value_sha256"] != _sha(json.dumps(key["recognized_value"])))):
            return False
    return True


@dataclass(frozen=True)
class ClaudeLessonDeliverySpec:
    body: str | None
    operation_id: str = "rsi-real-task"

    def __post_init__(self):
        context_text(self.body)
        if type(self.operation_id) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", self.operation_id) is None:
            raise ValueError("Claude lesson observation requires a bounded operation identity")

    @property
    def memory_text(self):
        return self.body

    @property
    def memory_sha256(self):
        return None if self.body is None else _sha(self.body)

    @property
    def timing(self):
        return ProbeReadTiming.TASK_START


def observation_config(spec: ClaudeLessonDeliverySpec) -> dict:
    if type(spec) is not ClaudeLessonDeliverySpec:
        raise ValueError("exact Claude lesson observation spec required")
    spec.__post_init__()
    context = context_text(spec.body)
    return {"operation_id": spec.operation_id, "body_sha256": spec.memory_sha256,
            "body_bytes": 0 if spec.body is None else len(spec.body.encode()),
            "context": context, "base_suffix": BASE_SUFFIX}


_CONTROLLER = r"""
function buildClaudeLessonMessagesObserver(c,persist,sha){
 const h=v=>sha(JSON.stringify(v)), bytes=v=>Buffer.byteLength(v,'utf8');
 const counts=()=>({ephemeral_default:0,ephemeral_5m:0,ephemeral_1h:0});
 const e={schema_version:'rsi-memory-v1.claude-lesson-messages-observation/v3',client_id:'claude2185-lessons-v1',
 delivery_channel:'native_argument_messages_observed',operation_id:c.operation_id,assigned:c.context!==null,
 body_sha256:c.body_sha256,body_bytes:c.body_bytes,context_sha256:c.context===null?null:sha(c.context),
 context_bytes:c.context===null?0:bytes(c.context),base_suffix_sha256:sha(c.base_suffix),base_suffix_bytes:bytes(c.base_suffix),
 status:'pending',error:null,exposed:null,observed_request_count:0,prepared_request_count:0,committed_request_count:0,
 response_started_count:0,response_completed_count:0,closed_request_count:0,pending_request_count:0,
 first_inference_sequence:null,first_committed_sequence:null,native_input_sha256:null,native_input_bytes:null,
 base_input_sha256:null,base_input_bytes:null,public_input_sha256:null,public_input_bytes:null,
 anchor_message_index:null,anchor_block_index:null,anchor_content_kind:null,anchor_text_sha256:null,
 anchor_block_sha256:null,history_prefix_sha256:null,history_prefix_message_count:null,history_anchor_checks:0,
 context_occurrences:null,application_status:'unobserved',gateway_injection_count:null,
 anchor_comparison_policy:'claude2185-user-text-ephemeral-ttl-cache-v1',last_anchor_block_sha256:null,
 last_history_prefix_sha256:null,stable_anchor_block_sha256:null,stable_history_prefix_sha256:null,
 first_cache_metadata_sha256:null,last_cache_metadata_sha256:null,cache_metadata_change_count:0,
 raw_anchor_block_change_count:0,raw_history_prefix_change_count:0,first_recognized_cache_counts:null,
 last_recognized_cache_counts:null,recognized_cache_counts:counts(),unsupported_cache_shape:null};
 let anchor=null;
 function fail(code){if(e.error===null)e.error=code;}
 function save(){
  e.pending_request_count=e.observed_request_count-e.closed_request_count;
  const n=e.observed_request_count,ok=n>0&&e.error===null&&e.prepared_request_count===n&&e.committed_request_count===n&&
   e.response_started_count===n&&e.response_completed_count===n&&e.closed_request_count===n;
  e.status=e.error!==null?'observation_error':ok?(e.assigned?'observed':'not_assigned'):'pending';
  e.exposed=ok?e.assigned:null;
  try{persist(JSON.parse(JSON.stringify(e)));}catch(_){fail('observer_persistence_failed');e.status='observation_error';e.exposed=null;}
 }
 function occurrences(text,needle){if(needle===null)return 0;let n=0,i=0;while((i=text.indexOf(needle,i))!==-1){n++;i+=needle.length;}return n;}
 const kind=v=>v===null?'null':Array.isArray(v)?'array':typeof v;
 function unsupported(v,mi,bi){
  if(e.unsupported_cache_shape!==null)return;
  const keys=kind(v)==='object'?Object.keys(v):[],raw=JSON.stringify(v);
  e.unsupported_cache_shape={request_sequence:e.observed_request_count,message_index:mi,block_index:bi,
   value_kind:kind(v),value_sha256:sha(raw),value_json_bytes:bytes(raw),object_key_count:kind(v)==='object'?keys.length:null,
   key_descriptors:keys.slice(0,8).map(k=>({known_name:k==='type'||k==='ttl'?k:null,name_sha256:sha(k),name_bytes:bytes(k),
    value_kind:kind(v[k]),recognized_value:k==='type'&&v[k]==='ephemeral'?'ephemeral':k==='ttl'&&(v[k]==='5m'||v[k]==='1h')?v[k]:null,
    value_sha256:h(v[k])})),key_descriptors_truncated:keys.length>8};
 }
 function texts(messages){
  const out=[];
  messages.forEach((m,mi)=>{
   if(!m||m.role!=='user')return;
   if(typeof m.content==='string')out.push({mi,bi:null,kind:'string',text:m.content,block:m.content});
   else if(Array.isArray(m.content))m.content.forEach((b,bi)=>{
    if(b&&b.type==='text'&&typeof b.text==='string')out.push({mi,bi,kind:'text_block',text:b.text,block:b});
   });
  });return out;
 }
 function comparisonPrefix(messages,mi){
  const cache=[],forms=counts();
  const prefix=messages.slice(0,mi+1).map((m,mj)=>{
   if(!m||m.role!=='user'||!Array.isArray(m.content))return m;
   const content=m.content.map((b,bj)=>{
    if(!b||b.type!=='text'||typeof b.text!=='string'||!Object.prototype.hasOwnProperty.call(b,'cache_control'))return b;
    const v=b.cache_control,keys=kind(v)==='object'?Object.keys(v):[],hasTtl=keys.includes('ttl');
    if(kind(v)!=='object'||v.type!=='ephemeral'||!keys.includes('type')||keys.length!==(hasTtl?2:1)||
      keys.some(k=>k!=='type'&&k!=='ttl')||(hasTtl&&v.ttl!=='5m'&&v.ttl!=='1h')){
     unsupported(v,mj,bj);fail('cache_metadata_shape_invalid');return b;
    }
    const control=hasTtl?{type:'ephemeral',ttl:v.ttl}:{type:'ephemeral'};
    forms[hasTtl?'ephemeral_'+v.ttl:'ephemeral_default']++;
    cache.push([mj,bj,Object.keys(b).indexOf('cache_control'),control,keys]);
    const copy={...b};delete copy.cache_control;return copy;
   });return {...m,content};
  });return {prefix,cacheHash:h(cache),forms};
 }
 function inspect(envelope){
  if(!envelope||Array.isArray(envelope)||!Array.isArray(envelope.messages)||
   Object.prototype.hasOwnProperty.call(envelope,'input')||Object.prototype.hasOwnProperty.call(envelope,'previous_response_id')){
   fail('messages_shape_invalid');return;
  }
  const ts=texts(envelope.messages);
  if(c.context!==null&&ts.reduce((n,t)=>n+occurrences(t.text,c.context),0)!==1){fail('context_occurrences_invalid');return;}
  const candidates=ts.filter(t=>{
   if(c.context!==null&&!t.text.endsWith(c.context))return false;
   const base=c.context===null?t.text:t.text.slice(0,-c.context.length);
   return base.endsWith(c.base_suffix)&&base.length>c.base_suffix.length;
  });
  if(candidates.length!==1){fail(candidates.length?'native_input_ambiguous':'first_native_input_missing');return;}
  const t=candidates[0],blockHash=h(t.block),prefixHash=h(envelope.messages.slice(0,t.mi+1));
  const comparison=comparisonPrefix(envelope.messages,t.mi);if(e.error!==null)return;
  const comparisonMessage=comparison.prefix[t.mi];
  const stableBlock=t.bi===null?comparisonMessage.content:comparisonMessage.content[t.bi];
  const stableBlockHash=h(stableBlock),stablePrefixHash=h(comparison.prefix);
  if(anchor===null){
   if(e.observed_request_count!==1){fail('first_native_input_missing');return;}
   const base=c.context===null?t.text:t.text.slice(0,-c.context.length),pub=base.slice(0,-c.base_suffix.length);
   anchor={mi:t.mi,bi:t.bi,kind:t.kind,textHash:sha(t.text),blockHash,prefixHash,
    stableBlockHash,stablePrefixHash,cacheHash:comparison.cacheHash};
   e.native_input_sha256=e.anchor_text_sha256=anchor.textHash;e.native_input_bytes=bytes(t.text);
   e.base_input_sha256=sha(base);e.base_input_bytes=bytes(base);e.public_input_sha256=sha(pub);e.public_input_bytes=bytes(pub);
   e.anchor_message_index=t.mi;e.anchor_block_index=t.bi;e.anchor_content_kind=t.kind;e.anchor_block_sha256=blockHash;
   e.history_prefix_sha256=prefixHash;e.history_prefix_message_count=t.mi+1;e.context_occurrences=c.context===null?0:1;
   e.stable_anchor_block_sha256=stableBlockHash;e.stable_history_prefix_sha256=stablePrefixHash;
   e.first_cache_metadata_sha256=comparison.cacheHash;
   e.first_recognized_cache_counts={...comparison.forms};
  }else{
   if(t.mi!==anchor.mi||t.bi!==anchor.bi||t.kind!==anchor.kind||sha(t.text)!==anchor.textHash||
    stableBlockHash!==anchor.stableBlockHash||stablePrefixHash!==anchor.stablePrefixHash){fail('history_anchor_changed');return;}
   const rawBlockChanged=blockHash!==anchor.blockHash,rawPrefixChanged=prefixHash!==anchor.prefixHash;
   const cacheChanged=comparison.cacheHash!==anchor.cacheHash;
   if(rawPrefixChanged!==cacheChanged||(rawBlockChanged&&!rawPrefixChanged)){fail('history_anchor_changed');return;}
   if(rawBlockChanged)e.raw_anchor_block_change_count++;
   if(rawPrefixChanged)e.raw_history_prefix_change_count++;
   if(cacheChanged)e.cache_metadata_change_count++;
   anchor.blockHash=blockHash;anchor.prefixHash=prefixHash;anchor.cacheHash=comparison.cacheHash;
   e.history_anchor_checks++;
  }
  e.last_anchor_block_sha256=blockHash;e.last_history_prefix_sha256=prefixHash;e.last_cache_metadata_sha256=comparison.cacheHash;
  e.last_recognized_cache_counts={...comparison.forms};
  for(const k of Object.keys(comparison.forms))e.recognized_cache_counts[k]+=comparison.forms[k];
  e.prepared_request_count++;
 }
 save();
 return {prepare(envelope){
  if(e.observed_request_count>=100){e.observed_request_count=101;fail('request_limit_exceeded');save();return {commit(){},responseStarted(){},close(){},writeFailed(){}};}
  const seq=++e.observed_request_count;if(e.first_inference_sequence===null)e.first_inference_sequence=seq;
  if(e.error===null){try{inspect(envelope);}catch(_){fail('observer_exception');}}
  save();let committed=false,responded=false,closed=false;
  return {commit(){if(committed){fail('commit_repeated');save();return;}committed=true;e.committed_request_count++;
    e.first_committed_sequence=e.first_committed_sequence===null?seq:Math.min(e.first_committed_sequence,seq);save();},
   responseStarted(){if(responded){fail('response_started_repeated');save();return;}responded=true;e.response_started_count++;save();},
   writeFailed(){fail('upstream_write_failed');save();},
   close(facts){if(closed){fail('close_repeated');save();return;}closed=true;e.closed_request_count++;
    if(!committed)fail('upstream_not_forwarded');
    if(responded&&facts&&facts.response_ended_successfully===true)e.response_completed_count++;else fail('response_incomplete');save();}};
 },snapshot(){return JSON.parse(JSON.stringify(e));}};
}
"""


def observer_javascript() -> str:
    return _CONTROLLER


def _once(source: str, before: str, after: str) -> str:
    if source.count(before) != 1:
        raise ValueError("Claude lesson observer insertion anchor differs")
    return source.replace(before, after, 1)


def build_observer_program(base_source: str, spec: ClaudeLessonDeliverySpec,
                           node_executable: PurePosixPath) -> GatewaySidecarProgram:
    if (type(base_source) is not str or not base_source
            or "function buildClaudeLessonMessagesObserver(" in base_source):
        raise ValueError("Claude lesson observer requires one unobserved base program")
    config = json.dumps(observation_config(spec), ensure_ascii=False, separators=(",", ":"))
    setup = (_CONTROLLER + "\nconst amlLessonFs=require('fs');\nconst amlLessonPath="
        + json.dumps(EVIDENCE_CONTAINER_PATH) + ";\nconst amlLessonFd=amlLessonFs.openSync(amlLessonPath,"
        "amlLessonFs.constants.O_WRONLY|amlLessonFs.constants.O_CREAT|amlLessonFs.constants.O_EXCL|amlLessonFs.constants.O_NOFOLLOW,0o600);\n"
        "const amlClaudeLesson=buildClaudeLessonMessagesObserver(" + config + ",v=>{const b=Buffer.from(JSON.stringify(v),'utf8');"
        "amlLessonFs.ftruncateSync(amlLessonFd,0);amlLessonFs.writeSync(amlLessonFd,b,0,b.length,0);},"
        "v=>crypto.createHash('sha256').update(v,'utf8').digest('hex'));\n")
    source = _once(base_source, "const http = require('http');", setup + "const http = require('http');")
    source = _once(source, "    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');",
        "    record.amlClaudeLessonObservation = amlClaudeLesson.prepare(envelope);\n"
        "    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');")
    source = _once(source, "  upstream.on('response', providerResponse => {\n    record.responseStarted = true;",
        "  upstream.on('response', providerResponse => {\n    record.responseStarted = true;\n"
        "    if(record.amlClaudeLessonObservation)record.amlClaudeLessonObservation.responseStarted();")
    source = _once(source, "  upstream.end(forwardingBuffer, () => {", "  upstream.end(forwardingBuffer, amlLessonWriteError => {\n"
        "    if(record.amlClaudeLessonObservation){if(amlLessonWriteError)record.amlClaudeLessonObservation.writeFailed();"
        "else record.amlClaudeLessonObservation.commit();}")
    source = _once(source, "function finishActiveRequest(record, status, providerStatus) {\n  if (record.finished) return;",
        "function finishActiveRequest(record, status, providerStatus) {\n  if (record.finished) return;\n"
        "  if(record.amlClaudeLessonObservation)record.amlClaudeLessonObservation.close({response_ended_successfully:record.responseEndedSuccessfully===true});")
    source = OBSERVER_MARKER + source
    if len(source.encode()) > MAX_SOURCE_BYTES:
        raise ValueError("Claude lesson observer exceeds the native sidecar argv budget")
    return GatewaySidecarProgram(node_executable=node_executable, server_source=source,
                                 server_source_sha256=_sha(source))


def _shape(payload: dict) -> bool:
    if type(payload) is not dict or set(payload) != EVIDENCE_FIELDS:
        return False
    if (payload["schema_version"] != SCHEMA or payload["client_id"] != CLIENT_ID
            or payload["delivery_channel"] != DELIVERY_CHANNEL
            or payload["anchor_comparison_policy"] != CACHE_COMPARISON_POLICY
            or type(payload["assigned"]) is not bool or payload["gateway_injection_count"] is not None
            or payload["application_status"] != "unobserved"
            or payload["status"] not in ("pending", "observed", "not_assigned", "observation_error")
            or payload["error"] not in (None, *ERRORS)
            or type(payload["operation_id"]) is not str
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", payload["operation_id"]) is None):
        return False
    counts = ("observed_request_count", "prepared_request_count", "committed_request_count", "response_started_count",
              "response_completed_count", "closed_request_count", "pending_request_count", "history_anchor_checks",
              "cache_metadata_change_count", "raw_anchor_block_change_count", "raw_history_prefix_change_count")
    if any(type(payload[k]) is not int or not 0 <= payload[k] <= 101 for k in counts):
        return False
    n = payload["observed_request_count"]
    unsupported = payload["unsupported_cache_shape"]
    if (not _cache_counts(payload["recognized_cache_counts"], 100000000)
            or any(payload[k] is not None and not _cache_counts(payload[k], 1000000)
                   for k in ("first_recognized_cache_counts", "last_recognized_cache_counts"))
            or unsupported is not None and (not _unsupported_shape(unsupported)
                   or payload["error"] != "cache_metadata_shape_invalid"
                   or unsupported["request_sequence"] > n)
            or payload["error"] == "cache_metadata_shape_invalid" and unsupported is None):
        return False
    if (any(payload[k] > n for k in counts if k != "observed_request_count")
            or payload["pending_request_count"] != n - payload["closed_request_count"]):
        return False
    for key in ("first_inference_sequence", "first_committed_sequence", "anchor_message_index", "anchor_block_index", "history_prefix_message_count"):
        if payload[key] is not None and (type(payload[key]) is not int or not 0 <= payload[key] <= 1000000):
            return False
    for key in ("body_sha256", "context_sha256", "base_suffix_sha256", "native_input_sha256", "base_input_sha256",
                "public_input_sha256", "anchor_text_sha256", "anchor_block_sha256", "history_prefix_sha256",
                "last_anchor_block_sha256", "last_history_prefix_sha256", "stable_anchor_block_sha256",
                "stable_history_prefix_sha256", "first_cache_metadata_sha256", "last_cache_metadata_sha256"):
        if payload[key] is not None and not _hex(payload[key]):
            return False
    for key in ("body_bytes", "context_bytes", "base_suffix_bytes", "native_input_bytes", "base_input_bytes", "public_input_bytes"):
        if payload[key] is not None and (type(payload[key]) is not int or not 0 <= payload[key] <= 16777216):
            return False
    if any(type(payload[key]) is not int for key in ("body_bytes", "context_bytes", "base_suffix_bytes")):
        return False
    return ((payload["exposed"] is None or type(payload["exposed"]) is bool)
            and (payload["context_occurrences"] is None or type(payload["context_occurrences"]) is int
                 and payload["context_occurrences"] in (0, 1)))


def validate_observation(observation: dict) -> bool:
    """Complete successful proxy-egress proof; never a model-use assertion."""
    if not _shape(observation):
        return False
    p, n = observation, observation["observed_request_count"]
    if (not 1 <= n <= 100 or p["error"] is not None
            or any(p[k] != n for k in ("prepared_request_count", "committed_request_count", "response_started_count", "response_completed_count", "closed_request_count"))
            or p["pending_request_count"] != 0 or p["history_anchor_checks"] != n - 1
            or p["first_inference_sequence"] != 1 or p["first_committed_sequence"] != 1
            or p["native_input_sha256"] != p["anchor_text_sha256"]
            or any(not _hex(p[k]) for k in ("native_input_sha256", "base_input_sha256", "public_input_sha256", "anchor_block_sha256", "history_prefix_sha256",
                "last_anchor_block_sha256", "last_history_prefix_sha256", "stable_anchor_block_sha256", "stable_history_prefix_sha256",
                "first_cache_metadata_sha256", "last_cache_metadata_sha256"))
            or type(p["anchor_message_index"]) is not int or p["history_prefix_message_count"] != p["anchor_message_index"] + 1
            or p["anchor_content_kind"] not in ("string", "text_block")
            or (p["anchor_block_index"] is not None if p["anchor_content_kind"] == "string" else type(p["anchor_block_index"]) is not int)
            or not all(type(p[k]) is int and p[k] > 0 for k in ("native_input_bytes", "base_input_bytes", "public_input_bytes"))
            or p["base_suffix_sha256"] != _sha(BASE_SUFFIX) or p["base_suffix_bytes"] != len(BASE_SUFFIX.encode())
            or p["base_input_bytes"] != p["public_input_bytes"] + p["base_suffix_bytes"]):
        return False
    if (p["unsupported_cache_shape"] is not None
            or not _cache_counts(p["first_recognized_cache_counts"], 1000000)
            or not _cache_counts(p["last_recognized_cache_counts"], 1000000)
            or not _cache_counts(p["recognized_cache_counts"], n * 1000000)):
        return False
    first, last, total = (p[k] for k in ("first_recognized_cache_counts", "last_recognized_cache_counts", "recognized_cache_counts"))
    if (n == 1 and not first == last == total
            or n >= 2 and any(not first[k] + last[k] <= total[k] <= first[k] + last[k] + (n - 2) * 1000000 for k in CACHE_FORMS)
            or p["cache_metadata_change_count"] == 0 and (
                first != last or any(total[k] != n * first[k] for k in CACHE_FORMS))):
        return False
    if not (0 <= p["raw_anchor_block_change_count"] <= p["raw_history_prefix_change_count"]
            == p["cache_metadata_change_count"] <= n - 1):
        return False
    for first, last, count in (("anchor_block_sha256", "last_anchor_block_sha256", "raw_anchor_block_change_count"),
                               ("history_prefix_sha256", "last_history_prefix_sha256", "raw_history_prefix_change_count"),
                               ("first_cache_metadata_sha256", "last_cache_metadata_sha256", "cache_metadata_change_count")):
        if p[count] == 0 and p[first] != p[last] or p[count] == 1 and p[first] == p[last]:
            return False
    if p["assigned"]:
        return (p["status"] == "observed" and p["exposed"] is True and p["context_occurrences"] == 1
                and _hex(p["body_sha256"]) and _hex(p["context_sha256"])
                and type(p["body_bytes"]) is int and 0 < p["body_bytes"] <= 6000
                and p["context_bytes"] > p["body_bytes"]
                and p["native_input_bytes"] == p["base_input_bytes"] + p["context_bytes"])
    return (p["status"] == "not_assigned" and p["exposed"] is False and p["context_occurrences"] == 0
            and p["body_sha256"] is p["context_sha256"] is None and p["body_bytes"] == p["context_bytes"] == 0
            and p["native_input_sha256"] == p["base_input_sha256"] and p["native_input_bytes"] == p["base_input_bytes"])


def validate_observation_metadata(observation: dict) -> bool:
    """Shape-only validation, including a bounded non-text unknown-cache summary.

    This permits retaining diagnostic metadata on an invalid observation. It
    never grants exposure, successful forwarding, or reader qualification.
    """
    return _shape(observation)


def validate_evidence(raw: str, spec: ClaudeLessonDeliverySpec) -> dict:
    if type(raw) is not str or len(raw.encode()) > 65536:
        raise ValueError("bounded Claude lesson observation metadata required")
    p = json.loads(raw)
    c = observation_config(spec)
    if (not _shape(p) or p["operation_id"] != spec.operation_id or p["assigned"] is not (spec.body is not None)
            or p["body_sha256"] != c["body_sha256"] or p["body_bytes"] != c["body_bytes"]
            or p["context_sha256"] != (None if c["context"] is None else _sha(c["context"]))
            or p["context_bytes"] != (0 if c["context"] is None else len(c["context"].encode()))
            or p["base_suffix_sha256"] != _sha(BASE_SUFFIX) or p["base_suffix_bytes"] != len(BASE_SUFFIX.encode())):
        raise ValueError("Claude lesson observation identity differs")
    return p


@dataclass(frozen=True)
class ClaudeLessonDelivery:
    body: str | None
    operation_id: str = "rsi-real-task"

    def __post_init__(self):
        self.spec.__post_init__()

    @property
    def spec(self):
        return ClaudeLessonDeliverySpec(self.body, self.operation_id)

    client_id = CLIENT_ID
    delivery_channel = DELIVERY_CHANNEL
    event_stage = "task_start"
    prompt_suffix = ""

    def bind_secret_filter(self, reject_bytes):
        if self.body is not None:
            reject_bytes(self.body.encode())
            reject_bytes(context_text(self.body).encode())

    def build_profile(self, profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
        if not is_claude_lesson_profile(profile):
            raise ValueError("Claude lesson observation requires the exact separately admitted profile")
        base = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, self.operation_id, None), prompt_suffix="").build_profile(profile)
        program = build_observer_program(base.sidecar_program.server_source, self.spec, base.sidecar_program.node_executable)
        values = {field.name: getattr(base, field.name) for field in fields(base) if field.name != "profile_content_sha256"}
        values["sidecar_program"] = program
        values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
        return ProductionGatewayProfile(**values)

    def validate_observation(self, observation: dict) -> bool:
        try:
            validate_evidence(json.dumps(observation, allow_nan=False), self.spec)
            return validate_observation(observation)
        except (ValueError, TypeError, KeyError):
            return False

    def observe(self, position) -> dict:
        unknown = {"schema_version": SCHEMA, "client_id": CLIENT_ID, "delivery_channel": DELIVERY_CHANNEL,
                   "status": "unknown", "exposed": None}
        try:
            runtime = position._task_environment._gateway_runtime
            container = runtime.deployment.container
            if not runtime._owned_container_labels(container, 5):
                return {**unknown, "observation_error": "gateway_owner_unproven"}
            program = ("const f=require('fs');const b=f.readFileSync(" + json.dumps(EVIDENCE_CONTAINER_PATH)
                       + ");if(b.length>65536)process.exit(2);process.stdout.write(b)")
            completed = runtime._command_runner(("docker", "exec", "--user", "10001:10001", container.container_id,
                str(runtime.deployment.control_node_executable), "-e", program), 5)
            if completed.returncode != 0:
                return {**unknown, "observation_error": "messages_evidence_unavailable"}
            return validate_evidence(completed.stdout, self.spec)
        except Exception:
            return {**unknown, "observation_error": "messages_evidence_invalid"}
