package proxy

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"lws/internal/pricing"
	"lws/internal/providers/openai"
)

func TestOpenAIStreams(t *testing.T) {
	for _, test := range []struct {
		name, path, options, first, last string
		cost                             int64
	}{
		{"chat", openai.ChatPath, `,"stream_options":{"include_obfuscation":false}`,
			"data: {\"choices\":[{}],\"usage\":null}\r\n\r\n",
			"data: {\"model\":\"gpt-5.4-mini\",\"usage\":{\"prompt_tokens\":90,\"completion_tokens\":5,\"prompt_tokens_details\":{\"cached_tokens\":50}}}\n\ndata: [DONE]\n\n",
			56_250_000},
		{"responses", openai.ResponsesPath, "",
			"event: response.output_text.delta\ndata: {\"type\":\"response.output_text.delta\",\"delta\":\"first\"}\n\n",
			"event: response.incomplete\ndata: {\"type\":\"response.incomplete\",\ndata: \"response\":{\"model\":\"gpt-5.4-mini\",\"usage\":{\"input_tokens\":10,\"output_tokens\":5,\"output_tokens_details\":{\"reasoning_tokens\":4}}}}\n\n",
			30_000_000},
		{"explicit opt out", openai.ChatPath, `,"stream_options":{"include_usage":false}`,
			"data: {\"choices\":[{}]}\n\n", "data: [DONE]\n\n", 0},
	} {
		t.Run(test.name, func(t *testing.T) {
			release := make(chan struct{}, 1)
			defer func() { release <- struct{}{} }()
			body := fmt.Sprintf(`{"stream":true,"model":"gpt-5.4-mini"%s}`, test.options)
			gateway, events := fixtureGateway(t, func(w http.ResponseWriter, r *http.Request) {
				var incoming struct {
					Options map[string]bool `json:"stream_options"`
				}
				if json.NewDecoder(r.Body).Decode(&incoming) != nil {
					t.Error("invalid upstream request")
				}
				if test.name == "chat" && (!incoming.Options["include_usage"] || incoming.Options["include_obfuscation"]) {
					t.Error("unexpected stream options")
				}
				if test.name == "explicit opt out" && incoming.Options["include_usage"] {
					t.Error("usage opt-out was overwritten")
				}
				w.Header().Set("Content-Type", "text/event-stream")
				_, _ = io.WriteString(w, test.first)
				w.(http.Flusher).Flush()
				select {
				case <-release:
				case <-r.Context().Done():
					return
				}
				_, _ = io.WriteString(w, test.last)
			})
			local := httptest.NewServer(gateway)
			defer local.Close()
			req, _ := http.NewRequest(http.MethodPost, local.URL+test.path, strings.NewReader(body))
			req.Header.Set("Authorization", "Bearer "+testClientKey)
			client := local.Client()
			client.Timeout = 5 * time.Second
			response, err := client.Do(req)
			if err != nil {
				t.Fatal(err)
			}
			defer response.Body.Close()
			reader := bufio.NewReader(response.Body)
			first := make([]byte, len(test.first))
			if _, err := io.ReadFull(reader, first); err != nil || string(first) != test.first {
				t.Fatal("first event was not forwarded before upstream completion")
			}
			release <- struct{}{}
			last, err := io.ReadAll(reader)
			if err != nil || string(last) != test.last {
				t.Fatalf("last SSE frame changed: %v %q", err, last)
			}
			a := <-events
			if !a.Stream || (test.cost == 0 && (a.Quote.Status != pricing.MissingUsage || a.PicoUSD != nil)) ||
				(test.cost != 0 && (a.PicoUSD == nil || *a.PicoUSD != test.cost)) {
				t.Fatalf("incorrect streaming cost: %+v", a)
			}
		})
	}
}

func TestEventReaderFragmentation(t *testing.T) {
	raw := ": ping\r\nevent: custom\r\ndata: a\r\ndata: b\r\n\r\ndata: c\r\r"
	var reader eventReader
	var events []string
	for i := range raw {
		reader.feed([]byte(raw[i:i+1]), func(name string, data []byte) {
			events = append(events, name+"="+string(data))
		})
	}
	if strings.Join(events, "|") != "custom=a\nb|=c" {
		t.Fatalf("incorrect parsing: %q", events)
	}
}
