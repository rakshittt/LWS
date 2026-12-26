package openai

import (
	"bytes"
	"encoding/json"

	"lws/internal/pricing"
	"lws/internal/providers"
)

const (
	ChatPath      = "/v1/chat/completions"
	ResponsesPath = "/v1/responses"
)

type inputDetails struct {
	Cached     int64 `json:"cached_tokens"`
	CacheWrite int64 `json:"cache_write_tokens"`
	Audio      int64 `json:"audio_tokens"`
	Writes     struct {
		TTL30m int64 `json:"ttl_30m_tokens"`
		TTL12h int64 `json:"ttl_12h_tokens"`
	} `json:"cache_write_tokens_details"`
}

type outputDetails struct {
	Reasoning int64 `json:"reasoning_tokens"`
	Audio     int64 `json:"audio_tokens"`
}

type usage struct {
	Prompt     *int64        `json:"prompt_tokens"`
	Completion *int64        `json:"completion_tokens"`
	PromptInfo inputDetails  `json:"prompt_tokens_details"`
	CompInfo   outputDetails `json:"completion_tokens_details"`
	Input      *int64        `json:"input_tokens"`
	Output     *int64        `json:"output_tokens"`
	InputInfo  inputDetails  `json:"input_tokens_details"`
	OutputInfo outputDetails `json:"output_tokens_details"`
}

func Observe(path string, data []byte) providers.Observation {
	var envelope struct {
		Model       string          `json:"model"`
		ServiceTier string          `json:"service_tier"`
		Usage       json.RawMessage `json:"usage"`
		ToolUsage   json.RawMessage `json:"tool_usage"`
	}
	if json.Unmarshal(data, &envelope) != nil {
		return providers.Observation{Issue: pricing.InvalidUsage}
	}
	observation := providers.Observation{Model: envelope.Model, Tier: envelope.ServiceTier}
	switch observation.Tier {
	case "":
		observation.Tier = "default"
	case "priority":
		observation.Tier = "fast"
	}
	if len(envelope.Usage) == 0 || bytes.Equal(envelope.Usage, []byte("null")) {
		return observation
	}
	var counts usage
	if json.Unmarshal(envelope.Usage, &counts) != nil {
		observation.Issue = pricing.InvalidUsage
		return observation
	}
	input, output := counts.Input, counts.Output
	inputInfo, outputInfo := counts.InputInfo, counts.OutputInfo
	if path == ChatPath {
		input, output = counts.Prompt, counts.Completion
		inputInfo, outputInfo = counts.PromptInfo, counts.CompInfo
	}
	if input == nil || output == nil || *input < 0 || *output < 0 ||
		inputInfo.Cached < 0 || inputInfo.Cached > *input ||
		inputInfo.CacheWrite < 0 || inputInfo.CacheWrite > *input-inputInfo.Cached ||
		inputInfo.Writes.TTL30m < 0 || inputInfo.Writes.TTL30m > inputInfo.CacheWrite ||
		inputInfo.Writes.TTL12h != inputInfo.CacheWrite-inputInfo.Writes.TTL30m ||
		outputInfo.Reasoning < 0 || outputInfo.Reasoning > *output ||
		inputInfo.Audio < 0 || outputInfo.Audio < 0 {
		observation.Issue = pricing.InvalidUsage
		return observation
	}
	observation.Usage = &pricing.Usage{
		Input: *input, CacheRead: inputInfo.Cached, Output: *output, Reasoning: outputInfo.Reasoning,
		CacheWrite30m: inputInfo.Writes.TTL30m, CacheWrite12h: inputInfo.Writes.TTL12h,
	}
	// The current price book prices token components. Tool invocations and audio can have separate charges.
	if inputInfo.Audio > 0 || outputInfo.Audio > 0 || hasToolUsage(envelope.ToolUsage) {
		observation.Issue = pricing.UnsupportedUsage
	}
	return observation
}

func hasToolUsage(raw json.RawMessage) bool {
	if len(raw) == 0 || bytes.Equal(raw, []byte("null")) {
		return false
	}
	var counters any
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	return decoder.Decode(&counters) != nil || nonzero(counters)
}

func nonzero(value any) bool {
	switch values := value.(type) {
	case nil:
		return false
	case map[string]any:
		for _, v := range values {
			if nonzero(v) {
				return true
			}
		}
		return false
	case json.Number:
		n, err := values.Float64()
		return err != nil || n != 0
	default:
		return true
	}
}
