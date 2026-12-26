package anthropic

import (
	"encoding/json"
	"math"

	"lws/internal/pricing"
	"lws/internal/providers"
)

const MessagesPath = "/v1/messages"

type message struct {
	Model string `json:"model"`
	Usage usage  `json:"usage"`
}

type usage struct {
	Input         *int64 `json:"input_tokens"`
	Output        *int64 `json:"output_tokens"`
	Read          int64  `json:"cache_read_input_tokens"`
	Write         int64  `json:"cache_creation_input_tokens"`
	CacheCreation *struct {
		TTL5m int64 `json:"ephemeral_5m_input_tokens"`
		TTL1h int64 `json:"ephemeral_1h_input_tokens"`
	} `json:"cache_creation"`
	OutputDetails struct {
		Thinking int64 `json:"thinking_tokens"`
	} `json:"output_tokens_details"`
	Tier       string           `json:"service_tier"`
	Speed      string           `json:"speed"`
	Geography  string           `json:"inference_geo"`
	ServerTool map[string]int64 `json:"server_tool_use"`
	Iterations []struct {
		Type string `json:"type"`
	} `json:"iterations"`
}

func Observe(data []byte) providers.Observation {
	var body message
	if json.Unmarshal(data, &body) != nil {
		return providers.Observation{Issue: pricing.InvalidUsage}
	}
	return body.observe()
}

func (m message) observe() providers.Observation {
	u := m.Usage
	o := providers.Observation{Model: m.Model, Tier: u.Tier}
	if o.Tier == "" || o.Tier == "standard" {
		o.Tier = "default"
	}
	if u.Input == nil || u.Output == nil {
		return o
	}
	if *u.Input < 0 || u.Read < 0 || u.Read > math.MaxInt64-*u.Input || u.Write < 0 ||
		u.Write > math.MaxInt64-*u.Input-u.Read || *u.Output < 0 ||
		u.OutputDetails.Thinking < 0 || u.OutputDetails.Thinking > *u.Output {
		o.Issue = pricing.InvalidUsage
		return o
	}
	five, hour := int64(0), int64(0)
	if u.CacheCreation == nil && u.Write > 0 {
		o.Issue = pricing.UnsupportedUsage
	}
	if u.CacheCreation != nil {
		five, hour = u.CacheCreation.TTL5m, u.CacheCreation.TTL1h
		if five < 0 || five > u.Write || hour != u.Write-five {
			o.Issue = pricing.InvalidUsage
			return o
		}
	}
	o.Usage = &pricing.Usage{
		Input: *u.Input + u.Read + u.Write, CacheRead: u.Read, CacheWrite5m: five, CacheWrite1h: hour,
		Output: *u.Output, Reasoning: u.OutputDetails.Thinking,
	}
	if (u.Speed != "" && u.Speed != "standard") || (u.Geography != "" && u.Geography != "global") {
		o.Issue = pricing.UnsupportedUsage
	}
	for _, count := range u.ServerTool {
		if count != 0 {
			o.Issue = pricing.UnsupportedUsage
		}
	}
	for _, iteration := range u.Iterations {
		if iteration.Type != "message" {
			o.Issue = pricing.UnsupportedUsage
		}
	}
	return o
}

type Stream struct {
	message message
	final   bool
	done    bool
	invalid bool
}

func (s *Stream) Event(name string, data []byte) {
	switch name {
	case "", "message_start", "message_delta", "message_stop", "error":
	default:
		return
	}
	var envelope struct {
		Type    string          `json:"type"`
		Message json.RawMessage `json:"message"`
		Usage   json.RawMessage `json:"usage"`
	}
	if json.Unmarshal(data, &envelope) != nil {
		return
	}
	switch envelope.Type {
	case "message_start":
		s.invalid = json.Unmarshal(envelope.Message, &s.message) != nil
	case "message_delta":
		if len(envelope.Usage) > 0 {
			var delta struct {
				Output *int64 `json:"output_tokens"`
			}
			if json.Unmarshal(envelope.Usage, &delta) != nil ||
				json.Unmarshal(envelope.Usage, &s.message.Usage) != nil {
				s.invalid = true
				return
			}
			s.final = s.final || delta.Output != nil
		}
	case "message_stop", "error":
		s.done = true
		if envelope.Type == "error" {
			s.final = false
		}
	}
}

func (s *Stream) Result() providers.Observation {
	if s.invalid {
		return providers.Observation{Issue: pricing.InvalidUsage}
	}
	if !s.final || !s.done {
		return providers.Observation{Model: s.message.Model}
	}
	return s.message.observe()
}

func (s *Stream) Complete() bool { return s.done }
