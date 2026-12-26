package openai

import (
	"bytes"
	"encoding/json"

	"lws/internal/providers"
)

type Stream struct {
	Path   string
	result providers.Observation
	done   bool
}

func (s *Stream) Event(name string, data []byte) {
	if s.Path == ChatPath {
		if bytes.Equal(data, []byte("[DONE]")) {
			s.done = true
			return
		}
		observation := Observe(ChatPath, data)
		if observation.Usage != nil || (observation.Model != "" && observation.Issue != "") {
			s.result = observation
		}
		return
	}
	if name != "" && name != "response.completed" && name != "response.incomplete" && name != "response.failed" {
		return
	}
	var envelope struct {
		Type     string          `json:"type"`
		Response json.RawMessage `json:"response"`
	}
	if json.Unmarshal(data, &envelope) != nil {
		return
	}
	switch envelope.Type {
	case "response.completed", "response.incomplete", "response.failed":
		s.result = Observe(ResponsesPath, envelope.Response)
		s.done = true
	}
}

func (s *Stream) Complete() bool { return s.done }

func (s *Stream) Result() providers.Observation { return s.result }

func WithChatStreamUsage(raw []byte) ([]byte, error) {
	var request map[string]json.RawMessage
	if err := json.Unmarshal(raw, &request); err != nil {
		return nil, err
	}
	options := make(map[string]json.RawMessage)
	if value := request["stream_options"]; value != nil && !bytes.Equal(value, []byte("null")) {
		if err := json.Unmarshal(value, &options); err != nil {
			// Preserve invalid options for the upstream API to validate.
			return raw, nil
		}
	}
	if _, specified := options["include_usage"]; specified {
		return raw, nil
	}
	options["include_usage"] = json.RawMessage("true")
	encoded, err := json.Marshal(options)
	if err != nil {
		return nil, err
	}
	request["stream_options"] = encoded
	return json.Marshal(request)
}
