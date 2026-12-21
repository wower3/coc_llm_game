"""Actual HTTP wire contracts, including three thinking policies; no external calls."""

from dataclasses import replace
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import httpx

from src_test.config.settings import ModelSettings
from src_test.domain.game.director import DirectorModelError, DirectorModelUnavailable, DirectorProtocolError
from src_test.infrastructure.llm.director_model import CompatibleDirectorModel
from src_test.service.harness.context_manager import ContextManager
from src_test.service.harness.director_actions import DirectorActions
from src_test.service.harness.model_messages import assistant_message


def reply_body(message=None, **updates):
    return {"choices":[{"finish_reason":"stop", "message":message or {"role":"assistant","content":"{}"}}], **updates}


class DirectorModelTests(unittest.TestCase):
    def settings(self):
        return ModelSettings(model="test-model",api_key="test-secret",base_url="https://test.invalid/v1",
                             temperature=0.2,timeout_seconds=1,json_mode=True)

    def test_tool_free_assistant_omits_empty_optional_calls_without_mutating_history(self):
        messages=[{'role':'user','content':'question'},
                  {'role':'assistant','content':'normal reply','reasoning_content':'PRIVATE_THINKING','tool_calls':[]},
                  {'role':'assistant','content':'another reply','tool_calls':None},
                  {'role':'user','content':'continue with the mounted tool'}]
        original=deepcopy(messages);requests=[]
        def receive(request):
            body=json.loads(request.content);requests.append(body)
            if any(m.get('role')=='assistant' and m.get('tool_calls')==[] for m in body['messages']):
                return httpx.Response(400,json={'error':{'message':'empty tool_calls array'}})
            return httpx.Response(200,json=reply_body())
        with httpx.Client(transport=httpx.MockTransport(receive)) as client:
            model=CompatibleDirectorModel(self.settings(),client=client);before=model.configuration_hash
            model.respond(messages,())
            self.assertEqual(model.configuration_hash,before)
        self.assertNotIn('tool_calls',requests[0]['messages'][1])
        self.assertNotIn('tool_calls',requests[0]['messages'][2])
        self.assertEqual(requests[0]['messages'][1]['reasoning_content'],'PRIVATE_THINKING')
        self.assertEqual(messages,original)

    def test_nonempty_tool_call_history_is_transmitted_unchanged(self):
        messages=[{'role':'assistant','content':'','reasoning_content':'PRIVATE_THINKING','tool_calls':[
            {'id':'one','type':'function','function':{'name':'lookup','arguments':'{}'}}]},
            {'role':'tool','tool_call_id':'one','content':'result'},
            {'role':'assistant','content':'plain reply','tool_calls':[]},
            {'role':'user','content':'continue'}]
        original=deepcopy(messages);model=CompatibleDirectorModel(self.settings())
        expected=deepcopy(messages);expected[2].pop('tool_calls')
        self.assertEqual(model.request_payload(messages,())['messages'],expected)
        self.assertEqual(messages,original)

    def test_lazy_client_is_not_created_until_call_and_redirects_are_disabled(self):
        with patch("src_test.infrastructure.llm.director_model.httpx.Client") as factory:
            CompatibleDirectorModel(self.settings())
            factory.assert_not_called()

    def test_thinking_modes_send_exact_wire_policy_and_have_distinct_profiles(self):
        requests=[]
        def receive(request):
            requests.append(json.loads(request.content))
            self.assertEqual(str(request.url),"https://test.invalid/v1/chat/completions")
            return httpx.Response(200,json=reply_body())
        with httpx.Client(transport=httpx.MockTransport(receive)) as client:
            models=[CompatibleDirectorModel(replace(self.settings(),thinking_mode=mode),client=client)
                    for mode in ("provider_default","low","disabled")]
            for model in models:
                model.respond([{"role":"user","content":"JSON"}],(*ContextManager.tool_specs(),*DirectorActions.tool_specs()))
        self.assertNotIn("thinking",requests[0])
        self.assertNotIn("reasoning_effort",requests[0])
        self.assertEqual(requests[1]["thinking"],{"type":"enabled"})
        self.assertEqual(requests[1]["reasoning_effort"],"low")
        self.assertEqual(requests[2]["thinking"],{"type":"disabled"})
        self.assertNotIn("reasoning_effort",requests[2])
        self.assertEqual(len({model.configuration_hash for model in models}),3)
        self.assertEqual(len(requests),3)
        for body in requests:
            self.assertEqual(body["response_format"],{"type":"json_object"})
            self.assertEqual(len(body["tools"]),13)
            self.assertEqual(sum(tool["function"]["name"] == "runtime_knowledge" for tool in body["tools"]), 1)
            self.assertEqual(body["tools"][0]["type"],"function")
            self.assertFalse(body["stream"])

    def test_private_reasoning_roundtrips_tools_and_never_appears_in_reply_dump(self):
        requests=[]
        def receive(request):
            requests.append(json.loads(request.content))
            if len(requests)==1:
                return httpx.Response(200,json=reply_body({"role":"assistant","content":None,
                    "reasoning_content":"PRIVATE_TRANSPORT_ONLY", "tool_calls":[{"id":"one","type":"function",
                        "function":{"name":"source_range","arguments":"{\"document_id\":\"source\"}"}}]}))
            return httpx.Response(200,json=reply_body({"role":"assistant","content":"{}","reasoning_content":"PRIVATE_FINAL"}))
        with httpx.Client(transport=httpx.MockTransport(receive)) as client:
            model=CompatibleDirectorModel(self.settings(),client=client)
            messages=[{"role":"user","content":"JSON"}]
            tools=({"name":"source_range","description":"read","parameters":{"type":"object"}},)
            first=model.respond(messages,tools)
            self.assertTrue(first.reasoning_present)
            self.assertNotIn("PRIVATE_TRANSPORT_ONLY",first.model_dump_json())
            self.assertNotIn("PRIVATE_TRANSPORT_ONLY",repr(first))
            messages.extend([assistant_message(first),{"role":"tool","tool_call_id":"one","content":"result"}])
            second=model.respond(messages,tools)
        self.assertEqual(requests[1]["messages"][1]["reasoning_content"],"PRIVATE_TRANSPORT_ONLY")
        self.assertEqual(second.content,"{}")
        self.assertEqual(first.tool_calls[0].arguments,{"document_id":"source"})

    def test_tool_free_review_omits_tools_and_default_does_not_assert_observed_mode(self):
        requests=[]
        with httpx.Client(transport=httpx.MockTransport(lambda r:(requests.append(json.loads(r.content)) or
                httpx.Response(200,json=reply_body())))) as client:
            result=CompatibleDirectorModel(self.settings(),client=client).respond([],())
        self.assertNotIn("tools",requests[0])
        self.assertFalse(result.reasoning_present)  # Absence is only an observation.

    def test_configuration_rejection_and_transient_errors_never_echo_provider_payload(self):
        for status in (400,401,403,404,422,429,503,302):
            calls=[]
            def receive(request):
                calls.append(request)
                return httpx.Response(status,text="PRIVATE_PROVIDER_PAYLOAD",headers={"Location":"https://other.invalid"})
            with httpx.Client(transport=httpx.MockTransport(receive)) as client:
                expected=DirectorModelUnavailable if status in (400,401,403,404,422) else DirectorModelError
                with self.assertRaises(expected) as caught:
                    CompatibleDirectorModel(self.settings(),client=client).respond([],())
            self.assertEqual(len(calls),1)
            self.assertNotIn("PRIVATE_PROVIDER_PAYLOAD",str(caught.exception))
            self.assertNotIn("test-secret",str(caught.exception))

    def test_timeout_is_classified_and_not_retried(self):
        calls=[]
        def receive(request):
            calls.append(request)
            raise httpx.ReadTimeout("PRIVATE_NETWORK",request=request)
        with httpx.Client(transport=httpx.MockTransport(receive)) as client:
            with self.assertRaises(DirectorModelError) as caught:
                CompatibleDirectorModel(self.settings(),client=client).respond([],())
        self.assertEqual(caught.exception.code,"provider_timeout")
        self.assertEqual(len(calls),1)

    def test_invalid_reply_stages_are_safe_and_never_return_partial_tools(self):
        good_tool = {"id": "good", "function": {"name": "read", "arguments": "{}"}}
        bad_tool = {"id": "PRIVATE_ID", "function": {"name": "read", "arguments": "PRIVATE_NOT_JSON"}}
        cases = (
            ("PRIVATE_NON_JSON_BODY", "response_json", "json_syntax", None),
            ({"choices": []}, "response_choice", "missing_choice", None),
            ({"choices": ["PRIVATE_CHOICE"]}, "response_choice", "invalid_type", None),
            ({"choices": [{"message": None}]}, "assistant_message", "invalid_type", None),
            (reply_body({"content": 0}), "assistant_content", "invalid_value", None),
            (reply_body({"tool_calls": [{"id": "PRIVATE_ID"}]}), "tool_call", "missing_field", 0),
            (reply_body({"tool_calls": [good_tool, bad_tool]}), "tool_arguments_json", "json_syntax", 1),
            (reply_body({"tool_calls": [{**bad_tool, "function": {"name": "read", "arguments": "[]"}}]}),
             "tool_arguments_shape", "invalid_value", 0),
            (reply_body({"tool_calls": [{**good_tool, "id": 0}]}), "tool_fields", "schema_validation", 0),
            (reply_body(usage={"completion_tokens_details": [1]}), "usage_metadata", "invalid_type", None),
            (reply_body({"content": "PRIVATE_TEXT", "reasoning_content": {"PRIVATE_THOUGHT": 1}}),
             "reply_fields", "schema_validation", None),
            (reply_body({"tool_calls": [{**good_tool, "function": {"name": "read", "arguments": '{"v":NaN}'}}]}),
             "reply_serialization", "invalid_value", None),
        )
        for mode in ("provider_default", "disabled"):
            for body, stage, reason, index in cases:
                with self.subTest(mode=mode, stage=stage, reason=reason):
                    response = httpx.Response(200, text=body) if isinstance(body, str) else httpx.Response(200, json=body)
                    with httpx.Client(transport=httpx.MockTransport(lambda request: response)) as client:
                        model = CompatibleDirectorModel(replace(self.settings(), thinking_mode=mode), client=client)
                        with self.assertRaises(DirectorProtocolError) as caught:
                            model.respond([], ())
                    error = caught.exception
                    diagnostics = {"protocol_stage": stage, "protocol_reason": reason}
                    if index is not None:
                        diagnostics["tool_index"] = index
                    self.assertEqual(error.code, "invalid_model_protocol")
                    self.assertEqual(error.diagnostics, diagnostics)
                    self.assertNotIn("PRIVATE", str(error) + json.dumps(error.diagnostics))

    def test_blank_content_can_be_parsed_at_the_transport_layer(self):
        body = reply_body({"content": "   "})
        with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body))) as client:
            reply = CompatibleDirectorModel(self.settings(), client=client).respond([], ())
        self.assertEqual((reply.content, reply.tool_calls), ("   ", ()))

    def test_truncation_is_a_terminal_model_error_with_only_safe_usage(self):
        body={"choices":[{"finish_reason":"length","message":{"content":"PRIVATE_PARTIAL",
              "reasoning_content":"PRIVATE_THOUGHT"}}],"usage":{"prompt_tokens":100,"completion_tokens":8192,
              "completion_tokens_details":{"reasoning_tokens":8100}}}
        requests=[]
        def receive(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200,json=body)
        from dataclasses import replace
        with httpx.Client(transport=httpx.MockTransport(receive)) as client:
            model=CompatibleDirectorModel(replace(self.settings(),max_output_tokens=8192),client=client)
            with self.assertRaises(DirectorModelError) as caught:model.respond([],())
        self.assertEqual(caught.exception.code,'model_output_truncated')
        self.assertEqual(caught.exception.diagnostics,{'finish_reason':'length','max_output_tokens':8192,
            'input_tokens':100,'output_tokens':8192,'reasoning_tokens':8100,'reasoning_present':True})
        self.assertEqual(requests[0]['max_tokens'],8192)
        self.assertEqual(len(requests),1)
        self.assertNotIn('PRIVATE',json.dumps(caught.exception.diagnostics)+str(caught.exception))
