// Derived from BoundaryML/baml, baml-language-0.20.1 and 0.28.0 (Apache-2.0).
// Modified by JEV Drill: local namespace, partial-counter observation and
// observation before answer decoding. See ../LICENSE and ../UPSTREAM.md.
class Usage {
    input_tokens: unknown?,
    output_tokens: unknown?,
}

class Response {
    answers: unknown?,
    usage: Usage?,
}

function observe(c: typesafeai.Client, input: ai.ModelTurnInput, on_usage: ((root.JevUsageObservation) -> void)?) -> ai.ModelTurn {
    let p = typesafeai.internal.plan(input);
    let sent = ai.wire.send_as_with_wire<Response>(
        ai.LlmTimeoutOptions._resolve(c.timeout)._apply(typesafeai.internal.request(c, input, p, false)),
        ai.events.ModelKey { provider: c.provider(), model: c.model },
        capture_wire = c.capture_wire,
    );
    let input_count = match (sent.value.usage) { let usage: Usage => usage.input_tokens, null => null };
    let output_count = match (sent.value.usage) { let usage: Usage => usage.output_tokens, null => null };
    let observation = root.JevUsageObservation {
        invocation_id: null,
        input_tokens: counter(input_count),
        output_tokens: counter(output_count),
        input_invalid: input_count != null && counter(input_count) == null,
        output_invalid: output_count != null && counter(output_count) == null,
        call_input_tokens: match (sent.call.usage) { let usage: ai.events.Usage => usage.input_tokens, null => null },
        call_output_tokens: match (sent.call.usage) { let usage: ai.events.Usage => usage.output_tokens, null => null },
        duration_ms: sent.call.timing.duration?.to_milliseconds(),
        first_output_ms: sent.call.timing.ttft?.to_milliseconds(),
    };
    if (on_usage != null) { on_usage(observation); }
    let answers = baml.json.decode<map<string, typesafeai.internal.Answer>>(baml.json.stringify(sent.value.answers));
    let values: map<string, unknown> = {};
    for (let leaf in p.leaves) {
        let answer: typesafeai.internal.Answer = answers.get(leaf.id) else {
            throw typesafeai.internal.failed(`Missing JEV answer ${leaf.id}`)
        };
        let _ = values.set(leaf.id, typesafeai.internal.decode(leaf, answer));
    }
    let value = typesafeai.internal.assemble(input.output_type, [], values);
    ai.internal.with_own_call(
        ai.ModelTurn {
            content: [ai.content.Text { text: baml.json.stringify(value) }],
            parsed_output: ai.ParsedOutput { value: value },
            stop_reason: ai.content.StopReason.Complete,
            calls: [],
            child_turns: [],
        },
        sent.call,
        complete_usage(observation),
        c.model,
        null,
    )
}

function counter(value: unknown) -> int? {
    if let count: int = value {
        if (count >= 0) { return count; }
    }
    null
}

function complete_usage(value: root.JevUsageObservation) -> ai.events.Usage? {
    if let input: int = value.input_tokens {
        if let output: int = value.output_tokens {
            return ai.events.Usage { input_tokens: input, output_tokens: output,
                cached_input_tokens: null, reasoning_tokens: null, uncached_input_tokens: input };
        }
    }
    null
}
