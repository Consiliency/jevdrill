// The provider's reflected boolean decoding loses the numeric noul. Supply
// ordered leaves directly to its request renderer and retain the documented same-answer choice distribution.
class CatalogQuestion {
    key: string,
    instructions: string,
    options: typesafeai.internal.ChoiceOption[],
}

function catalog_plan(state: string, questions: CatalogQuestion[]) -> typesafeai.internal.Plan {
    let leaves: typesafeai.internal.Leaf[] = [];
    let ty = IsSuitable@spec("", "").output_type();
    for (let q in questions) {
        leaves.push(typesafeai.internal.Leaf {
            id: q.key, ty: ty,
            instructions: q.instructions, options: q.options,
        });
    }
    typesafeai.internal.Plan { state: state, leaves: leaves }
}

// The request renderer needs a tool-free turn. The plan above supplies
// the entire state and all instructions, without rendering the carrier.
function catalog_turn() -> ai.ModelTurnInput {
    let spec = IsSuitable@spec("", "");
    ai.ModelTurnInput {
        prompt: spec.prompt_template, journal: ai.Journal.new(spec),
        toolbox: spec.tools(), output_type: spec.output_type()
    }
}

function catalog_request_shape(state: string, questions: CatalogQuestion[], model: string, long_context: bool) -> string {
    let cl = typesafeai.Client.new(model = model, api_key = "preview", capture_wire = false, long_context = long_context);
    typesafeai.internal.request(cl, catalog_turn(), catalog_plan(state, questions), true).body
}

// https://docs.typesafe.ai/api/system-one.md, ChoiceAnswer. The pinned
// typesafeai.internal.Answer omits probabilities. Never substitute confidence.
class CatalogAnswer {
    type: string,
    choice: string?,
    noul: float?,
    probabilities: map<string, float>?,
}

class CatalogResponse {
    model: unknown?,
    answers: unknown?,
    usage: root.typesafe_patch.internal.Usage?,
}

function ObserveCatalog(state: string, questions: CatalogQuestion[], model: string, long_context: bool, timeout_ms: int, on_usage: (JevUsageObservation) -> void, mock: bool) -> map<string, CatalogAnswer> {
    let timeout = baml.time.Duration.from_milliseconds(timeout_ms);
    let cl = if (mock) {
        typesafeai.Client.new(model = model, api_key = "synthetic-secret", base_url = loopback_url(), timeout = timeout, capture_wire = false, long_context = long_context)
    } else {
        typesafeai.Client.new(model = model, timeout = timeout, capture_wire = false, long_context = long_context)
    };
    let req = typesafeai.internal.request(cl, catalog_turn(), catalog_plan(state, questions), false);
    let sent = ai.wire.send_as_with_wire<CatalogResponse>(
        ai.LlmTimeoutOptions._resolve(cl.timeout)._apply(req),
        ai.events.ModelKey { provider: cl.provider(), model: cl.model },
        capture_wire = false,
    );
    // As in typesafe_patch.internal.observe, project usage before decoding
    // answers. Never return the call event, its headers or a response body.
    let input_count = match (sent.value.usage) { let usage: root.typesafe_patch.internal.Usage => usage.input_tokens, null => null };
    let output_count = match (sent.value.usage) { let usage: root.typesafe_patch.internal.Usage => usage.output_tokens, null => null };
    let input_tokens = root.typesafe_patch.internal.counter(input_count);
    let output_tokens = root.typesafe_patch.internal.counter(output_count);
    on_usage(JevUsageObservation {
        invocation_id: null,
        input_tokens: input_tokens, output_tokens: output_tokens,
        input_invalid: input_count != null && input_tokens == null,
        output_invalid: output_count != null && output_tokens == null,
        call_input_tokens: match (sent.call.usage) { let usage: ai.events.Usage => usage.input_tokens, null => null },
        call_output_tokens: match (sent.call.usage) { let usage: ai.events.Usage => usage.output_tokens, null => null },
        duration_ms: sent.call.timing.duration?.to_milliseconds(),
        first_output_ms: sent.call.timing.ttft?.to_milliseconds(),
    });
    if (sent.value.model != model) { throw typesafeai.internal.failed("Catalog model mismatch") }
    baml.json.decode<map<string, CatalogAnswer>>(baml.json.stringify(sent.value.answers))
}
