package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"regexp"
	"strings"
	"time"

	"lws/internal/attribution"
	"lws/internal/events"
	"lws/internal/pricing"
	"lws/internal/providers"
	"lws/internal/providers/anthropic"
	"lws/internal/providers/openai"
)

type record struct {
	Version     int              `json:"schema_version"`
	ID          string           `json:"attempt_id"`
	Request     string           `json:"request_id"`
	ProviderID  string           `json:"provider_request_id"`
	Provider    string           `json:"provider"`
	Endpoint    string           `json:"endpoint"`
	Requested   string           `json:"requested_model"`
	Served      string           `json:"served_model"`
	Tier        string           `json:"service_tier"`
	Tags        attribution.Tags `json:"tags"`
	Started     time.Time        `json:"started_at"`
	Finished    time.Time        `json:"finished_at"`
	Stream      *bool            `json:"stream"`
	Status      string           `json:"status"`
	Usage       json.RawMessage  `json:"usage"`
	Unsupported bool             `json:"unsupported_usage"`
}

var idPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)
var opaque = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}$`)
var invalid = errors.New("invalid metadata")

// JSON's default decoder accepts duplicate and case-insensitive keys. Reject
// alternate spellings, null counts and nested arbitrary content at the boundary.
var fieldName = regexp.MustCompile(`^[a-z][a-z0-9_]*$`)

func uniqueObject(dec *json.Decoder, depth int) bool {
	if depth > 5 {
		return false
	}
	keys := make(map[string]bool)
	for dec.More() {
		tok, err := dec.Token()
		name, ok := tok.(string)
		if err != nil || !ok || !fieldName.MatchString(name) || keys[name] {
			return false
		}
		keys[name] = true
		value, err := dec.Token()
		if err != nil || value == nil && (depth != 0 || name != "usage") {
			return false
		}
		if d, ok := value.(json.Delim); ok && (d != '{' || !uniqueObject(dec, depth+1)) {
			return false
		}
	}
	end, err := dec.Token()
	return err == nil && end == json.Delim('}')
}

var inputFields = map[string]bool{"cached_tokens": true, "cache_write_tokens": true, "audio_tokens": true}
var outputFields = map[string]bool{"reasoning_tokens": true, "audio_tokens": true, "accepted_prediction_tokens": true, "rejected_prediction_tokens": true}

// Only provider count fields may reach the shared response parsers.
func validUsage(path, parent string, obj map[string]json.RawMessage) bool {
	for key, value := range obj {
		allowed := false
		nested := false
		switch parent {
		case "":
			switch path {
			case openai.ChatPath:
				allowed = key == "prompt_tokens" || key == "completion_tokens" || key == "total_tokens"
				nested = key == "prompt_tokens_details" || key == "completion_tokens_details"
			case openai.ResponsesPath:
				allowed = key == "input_tokens" || key == "output_tokens" || key == "total_tokens"
				nested = key == "input_tokens_details" || key == "output_tokens_details"
			case anthropic.MessagesPath:
				allowed = key == "input_tokens" || key == "output_tokens" || key == "cache_read_input_tokens" || key == "cache_creation_input_tokens"
				nested = key == "cache_creation" || key == "output_tokens_details"
			}
		case "input_tokens_details", "prompt_tokens_details":
			allowed = inputFields[key]
			nested = key == "cache_write_tokens_details"
		case "output_tokens_details", "completion_tokens_details":
			allowed = outputFields[key]
			if path == anthropic.MessagesPath {
				allowed = key == "thinking_tokens"
			}
		case "cache_write_tokens_details":
			allowed = key == "ttl_30m_tokens" || key == "ttl_12h_tokens"
		case "cache_creation":
			allowed = key == "ephemeral_5m_input_tokens" || key == "ephemeral_1h_input_tokens"
		}
		if nested {
			var child map[string]json.RawMessage
			if json.Unmarshal(value, &child) != nil || !validUsage(path, key, child) {
				return false
			}
		} else {
			var count int64
			if !allowed || json.Unmarshal(value, &count) != nil || count < 0 {
				return false
			}
		}
	}
	return true
}

func observe(r record) (providers.Observation, error) {
	var counts map[string]json.RawMessage
	if len(r.Usage) > 0 && (json.Unmarshal(r.Usage, &counts) != nil || !validUsage(r.Endpoint, "", counts)) {
		return providers.Observation{}, invalid
	}
	var obs providers.Observation
	wrapper, _ := json.Marshal(map[string]any{"service_tier": r.Tier, "usage": r.Usage})
	switch {
	case r.Provider == "openai" && (r.Endpoint == openai.ChatPath || r.Endpoint == openai.ResponsesPath):
		obs = openai.Observe(r.Endpoint, wrapper)
	case r.Provider == "anthropic" && r.Endpoint == anthropic.MessagesPath:
		obs = anthropic.Observe(wrapper)
		obs.Tier = r.Tier
		if obs.Tier == "standard" || obs.Tier == "" {
			obs.Tier = "default"
		}
	default:
		return obs, invalid
	}
	if r.Unsupported {
		obs.Issue = pricing.UnsupportedUsage
	}
	return obs, nil
}

func normalize(raw []byte, f feed, book *pricing.Book, now time.Time) ([]byte, error) {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	tok, err := dec.Token()
	var r record
	if err != nil || tok != json.Delim('{') || !uniqueObject(dec, 0) || strict(raw, &r) != nil || r.Version != 2 ||
		!idPattern.MatchString(r.ID) || r.Provider != f.Provider || !opaque.MatchString(r.Requested) ||
		r.Started.Location() != time.UTC || r.Finished.Location() != time.UTC ||
		r.Started.Before(now.AddDate(0, 0, -366)) || r.Finished.Before(r.Started) || r.Finished.After(now.Add(5*time.Second)) ||
		r.Stream == nil || (r.Status != "ok" && r.Status != "cancelled" && r.Status != "error") {
		return nil, invalid
	}
	for _, tag := range []*string{&r.Tags.Customer, &r.Tags.Feature, &r.Tags.Team, &r.Tags.Env, &r.Tags.RunID} {
		if *tag == "" {
			*tag = attribution.Unattributed
		}
	}
	for _, v := range []string{r.Request, r.ProviderID, r.Served, r.Tier, r.Requested, r.Tags.Customer, r.Tags.Feature, r.Tags.Team, r.Tags.Env, r.Tags.RunID} {
		if v != "" && (!opaque.MatchString(v) || strings.HasPrefix(strings.ToLower(v), "sk-")) {
			return nil, invalid
		}
	}
	obs, err := observe(r)
	if err != nil {
		return nil, err
	}
	q := book.Cost(f.Provider, r.Served, obs.Tier, obs.Usage)
	if obs.Issue != "" {
		q = pricing.Quote{Status: obs.Issue}
	} else if obs.Usage != nil && r.Started.Before(book.EffectiveFrom) {
		q = pricing.Quote{Status: pricing.Unpriced}
	}
	if r.Request == "" {
		r.Request = r.ID
	}
	event := struct {
		Feed string `json:"feed_id"`
		events.Attempt
	}{f.ID, events.Attempt{
		SchemaVersion: 2, AttemptID: r.ID, RequestID: r.Request, ProjectID: f.Project, Provider: f.Provider,
		ProviderAccount: "direct:" + f.Scope, ProviderID: r.ProviderID, Tags: r.Tags, Endpoint: r.Endpoint,
		RequestedModel: r.Requested, ServedModel: r.Served, ServiceTier: obs.Tier, Stream: *r.Stream,
		StartedAt: r.Started, FinishedAt: r.Finished, Status: r.Status, Usage: obs.Usage,
		PriceVersion: book.Version, PriceSHA256: book.SHA256, Quote: q,
	}}
	return json.Marshal(event)
}
