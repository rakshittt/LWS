package proxy

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"net/url"
	"strings"
	"sync/atomic"
	"time"

	"lws/internal/attribution"
	"lws/internal/budget"
	"lws/internal/events"
	"lws/internal/pricing"
	"lws/internal/providers"
	"lws/internal/providers/anthropic"
	"lws/internal/providers/openai"
)

const (
	requestLimit    = 32 << 20
	inspectionLimit = 8 << 20
)

type Upstream struct {
	Origin  *url.URL
	APIKey  string
	Account string
}

// CompatibleUpstream uses the OpenAI Chat Completions wire format. Origin.Path
// may contain the provider's API prefix, such as /openai/v1.
type CompatibleUpstream struct {
	Upstream
	RequestStreamUsage bool
	StandardUsageRates bool
}

// CredentialSource resolves a project's BYOK provider secret for native routes.
type CredentialSource interface {
	Provider(ctx context.Context, projectID, provider string) (apiKey, account string, err error)
}

type Gateway struct {
	OpenAI            Upstream
	Anthropic         Upstream
	Compatible        map[string]CompatibleUpstream
	Keys              attribution.Keys
	Lookup            attribution.Lookup
	Credentials       CredentialSource
	DevFallback       bool
	Ready             func(context.Context) error
	Book              *pricing.Book
	Client            *http.Client
	Record            events.Sink
	Budget            *budget.Gate
	TagKey            []byte
	forwardStarted    atomic.Uint64
	forwardFinished   atomic.Uint64
	budgetUnavailable atomic.Uint64
}

func (g *Gateway) ForwardCounts() (started, finished uint64) {
	finished = g.forwardFinished.Load()
	return g.forwardStarted.Load(), finished
}

func (g *Gateway) BudgetUnavailableCount() uint64 {
	return g.budgetUnavailable.Load()
}

func Client() *http.Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.MaxIdleConnsPerHost = 128
	transport.ResponseHeaderTimeout = 2 * time.Minute
	return &http.Client{
		Transport: transport,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
}

func (g *Gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/healthz" && r.Method == http.MethodGet {
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if r.URL.Path == "/readyz" && r.Method == http.MethodGet {
		if g.Ready != nil {
			ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
			defer cancel()
			if err := g.Ready(ctx); err != nil {
				w.WriteHeader(http.StatusServiceUnavailable)
				return
			}
		}
		w.WriteHeader(http.StatusNoContent)
		return
	}
	var target Upstream
	var provider, wirePath string
	var compatible, requestStreamUsage bool
	priceUsage := true
	switch r.URL.Path {
	case anthropic.MessagesPath:
		target, provider, wirePath = g.Anthropic, "anthropic", anthropic.MessagesPath
	case openai.ChatPath, openai.ResponsesPath:
		target, provider, wirePath = g.OpenAI, "openai", r.URL.Path
		requestStreamUsage = true
	default:
		path, named := strings.CutPrefix(r.URL.Path, "/providers/")
		id, endpoint, found := strings.Cut(path, "/")
		configured, enabled := g.Compatible[id]
		if !named || !found || "/"+endpoint != openai.ChatPath || !enabled {
			errorResponse(w, 404, "unknown endpoint", "invalid_request_error")
			return
		}
		target, provider, wirePath = configured.Upstream, id, openai.ChatPath
		compatible, requestStreamUsage, priceUsage = true, configured.RequestStreamUsage, configured.StandardUsageRates
	}
	isAnthropic := wirePath == anthropic.MessagesPath
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", "POST")
		errorResponse(w, 405, "method not allowed", "invalid_request_error")
		return
	}
	key, ok := g.Keys.AuthenticateWithLookup(r.Header, isAnthropic, g.Lookup)
	if !ok {
		errorResponse(w, 401, "invalid gateway API key", "authentication_error")
		return
	}
	if target.Origin == nil {
		errorResponse(w, 503, "provider is unavailable", "api_error")
		return
	}
	if !compatible && (target.APIKey == "" || g.Credentials != nil) {
		resolved, account, err := g.resolveProvider(r.Context(), key.ProjectID, provider, target)
		if err != nil {
			errorResponse(w, 503, err.Error(), "api_error")
			return
		}
		target.APIKey, target.Account = resolved, account
	}
	if target.APIKey == "" && !compatible {
		errorResponse(w, 503, "provider credential is not configured", "api_error")
		return
	}
	tags, err := attribution.ReadTags(r.Header)
	if err != nil {
		errorResponse(w, 400, "invalid attribution header", "invalid_request_error")
		return
	}
	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, requestLimit))
	if err != nil {
		var large *http.MaxBytesError
		if errors.As(err, &large) {
			errorResponse(w, 413, "request too large", "invalid_request_error")
		} else {
			errorResponse(w, 400, "could not read request", "invalid_request_error")
		}
		return
	}
	var payload budget.Request
	if json.Unmarshal(raw, &payload) != nil || payload.Model == "" || len(payload.Model) > 200 {
		errorResponse(w, 400, "expected a JSON request with a model", "invalid_request_error")
		return
	}
	if payload.Stream && wirePath == openai.ChatPath && requestStreamUsage {
		raw, err = openai.WithChatStreamUsage(raw)
		if err != nil {
			errorResponse(w, 400, "invalid streaming request", "invalid_request_error")
			return
		}
	}

	now := time.Now().UTC()
	id := newID()
	attempt := events.Attempt{
		SchemaVersion: 1, AttemptID: id, RequestID: id, ProjectID: key.ProjectID, VirtualKeyID: key.ID,
		Tags: tags, Provider: provider, ProviderAccount: target.Account, Endpoint: wirePath,
		RequestedModel: payload.Model, StartedAt: now, Stream: payload.Stream,
		PriceVersion: g.Book.Version, PriceSHA256: g.Book.SHA256,
		Quote: pricing.Quote{Status: pricing.MissingUsage},
	}
	var reservation *budget.Reservation
	if g.Budget != nil {
		var reason string
		reservation, reason = g.Budget.Begin(r.Context(), attempt, payload, raw)
		if reason != "" {
			if reservation != nil {
				// The reserve command may have succeeded before a connection timed out.
				g.Budget.Finish(context.WithoutCancel(r.Context()), reservation, nil, false)
			}
			code := http.StatusTooManyRequests
			if reason == budget.Unavailable || reason == "ledger_unavailable" {
				code = http.StatusServiceUnavailable
				g.budgetUnavailable.Add(1)
			}
			errorResponse(w, code, reason, reason)
			return
		}
	}
	forwarded := false
	defer func() {
		attempt.FinishedAt = time.Now().UTC()
		if forwarded {
			g.forwardFinished.Add(1)
		}
		if reservation != nil {
			attempt.Reservation = g.Budget.Finish(context.WithoutCancel(r.Context()), reservation, attempt.PicoUSD, forwarded)
		}
		if g.Record != nil {
			attempt.Tags = attempt.Tags.Redact(g.TagKey)
			g.Record(attempt)
		}
	}()

	upstream := *target.Origin
	if compatible {
		upstream.Path = strings.TrimRight(upstream.Path, "/") + "/chat/completions"
	} else {
		upstream.Path = wirePath
	}
	upstream.RawQuery = r.URL.RawQuery
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Minute)
	defer cancel()
	out, err := http.NewRequestWithContext(ctx, http.MethodPost, upstream.String(), bytes.NewReader(raw))
	if err != nil {
		attempt.Status = "gateway_error"
		errorResponse(w, 502, "upstream unavailable", "api_error")
		return
	}
	headerNames := []string{"Content-Type", "Accept", "Idempotency-Key"}
	if isAnthropic {
		headerNames = append(headerNames, "Anthropic-Version", "Anthropic-Beta")
	} else {
		headerNames = append(headerNames, "OpenAI-Beta")
	}
	for _, header := range headerNames {
		for _, value := range r.Header.Values(header) {
			out.Header.Add(header, value)
		}
	}
	if out.Header.Get("Content-Type") == "" {
		out.Header.Set("Content-Type", "application/json")
	}
	if isAnthropic {
		out.Header.Set("X-Api-Key", target.APIKey)
		if out.Header.Get("Anthropic-Version") == "" {
			out.Header.Set("Anthropic-Version", "2023-06-01")
		}
	} else if target.APIKey != "" {
		out.Header.Set("Authorization", "Bearer "+target.APIKey)
	}
	// Count each forwarded POST once, including requests carrying an idempotency key.
	out.GetBody = nil

	forwarded = true
	g.forwardStarted.Add(1)
	response, err := g.Client.Do(out)
	if err != nil {
		attempt.Status = "upstream_error"
		if r.Context().Err() != nil {
			attempt.Status = "client_disconnected"
		}
		errorResponse(w, 502, "upstream unavailable", "api_error")
		return
	}
	defer response.Body.Close()

	firstByte := time.Since(now).Microseconds()
	attempt.TTFBMicros = &firstByte
	attempt.HTTPStatus = response.StatusCode
	attempt.ProviderID = response.Header.Get("X-Request-Id")
	if isAnthropic {
		attempt.ProviderID = response.Header.Get("Request-Id")
	}
	attempt.Status = "completed"
	if response.StatusCode >= 400 {
		attempt.Status = "provider_error"
	}
	copyResponseHeaders(w.Header(), response.Header)
	w.WriteHeader(response.StatusCode)

	mediaType, _, _ := mime.ParseMediaType(response.Header.Get("Content-Type"))
	if mediaType == "text/event-stream" {
		var observer streamObserver = &openai.Stream{Path: wirePath}
		if isAnthropic {
			observer = &anthropic.Stream{}
		}
		result, err := relayStream(w, response.Body, observer)
		if err != nil {
			attempt.Status = "interrupted"
		}
		if hasObservation(result) {
			g.price(&attempt, result, priceUsage)
		}
		return
	}
	var capture limitedCapture
	reader := io.Reader(response.Body)
	if mediaType == "application/json" || mediaType == "" {
		reader = io.TeeReader(reader, &capture)
	}
	_, err = io.Copy(w, reader)
	if err != nil {
		attempt.Status = "interrupted"
		return
	}
	if capture.Len() == 0 || capture.truncated {
		return
	}
	var observed providers.Observation
	if isAnthropic {
		observed = anthropic.Observe(capture.Bytes())
	} else {
		observed = openai.Observe(wirePath, capture.Bytes())
	}
	g.price(&attempt, observed, priceUsage)
}

func (g *Gateway) resolveProvider(ctx context.Context, projectID, provider string, fallback Upstream) (apiKey, account string, err error) {
	if g.Credentials != nil {
		apiKey, account, err = g.Credentials.Provider(ctx, projectID, provider)
		if err == nil && apiKey != "" {
			if account == "" {
				account = "default"
			}
			return apiKey, account, nil
		}
		if !g.DevFallback {
			if err == nil {
				err = errors.New("provider credential is not configured")
			}
			return "", "", err
		}
	}
	if fallback.APIKey == "" {
		return "", "", errors.New("provider credential is not configured")
	}
	account = fallback.Account
	if account == "" {
		account = "default"
	}
	return fallback.APIKey, account, nil
}

func (g *Gateway) price(attempt *events.Attempt, observed providers.Observation, priceUsage bool) {
	attempt.ServedModel, attempt.ServiceTier, attempt.Usage = observed.Model, observed.Tier, observed.Usage
	switch {
	case observed.Issue != "":
		attempt.Quote = pricing.Quote{Status: observed.Issue}
	case observed.Usage != nil && (!priceUsage || attempt.StartedAt.Before(g.Book.EffectiveFrom)):
		attempt.Quote = pricing.Quote{Status: pricing.Unpriced}
	default:
		attempt.Quote = g.Book.Cost(attempt.Provider, observed.Model, observed.Tier, observed.Usage)
	}
}

func errorResponse(w http.ResponseWriter, status int, message, kind string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{"error": map[string]string{"message": message, "type": kind}})
}

func copyResponseHeaders(to, from http.Header) {
	headers := from.Clone()
	for _, value := range headers.Values("Connection") {
		for _, name := range splitHeader(value) {
			headers.Del(name)
		}
	}
	for _, key := range []string{"Connection", "Proxy-Connection", "Keep-Alive", "Proxy-Authenticate",
		"Proxy-Authorization", "TE", "Trailer", "Transfer-Encoding", "Upgrade", "Set-Cookie"} {
		headers.Del(key)
	}
	for key, values := range headers {
		to[key] = values
	}
}

type limitedCapture struct {
	bytes.Buffer
	truncated bool
}

func (b *limitedCapture) Write(p []byte) (int, error) {
	n := min(inspectionLimit-b.Len(), len(p))
	_, _ = b.Buffer.Write(p[:n])
	b.truncated = b.truncated || n < len(p)
	return len(p), nil
}
