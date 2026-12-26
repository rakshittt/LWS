// The collector accepts offline usage metadata only. It never calls a model.
package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"
	"lws/internal/attribution"
	"lws/internal/pricing"
)

const stream = "lws:usage:v2"
const maxBatch = 64

type feed struct {
	ID       string `json:"id"`
	Project  string `json:"project_id"`
	Provider string `json:"provider"`
	Scope    string `json:"scope_id"`
	Digest   string `json:"sha256"`
}

type collector struct {
	feeds map[[32]byte]feed
	book  *pricing.Book
	put   func(context.Context, []byte) error
}

var validID = regexp.MustCompile(`^[a-zA-Z0-9._-]{1,96}$`)
var validScope = regexp.MustCompile(`^(proj_|wrkspc_)[a-zA-Z0-9_-]{1,128}$`)

func configuration(raw string) (map[[32]byte]feed, error) {
	var configs []feed
	invalid := errors.New("invalid feed configuration")
	if json.Unmarshal([]byte(raw), &configs) != nil || len(configs) == 0 {
		return nil, invalid
	}
	feeds := make(map[[32]byte]feed)
	seen := make(map[string]bool)
	for _, f := range configs {
		digest, err := hex.DecodeString(f.Digest)
		prefix := map[string]string{"openai": "proj_", "anthropic": "wrkspc_"}[f.Provider]
		if err != nil || len(digest) != 32 || prefix == "" || !validScope.MatchString(f.Scope) || !strings.HasPrefix(f.Scope, prefix) ||
			!validID.MatchString(f.ID) || !validID.MatchString(f.Project) || seen[f.ID] {
			return nil, invalid
		}
		key := [32]byte(digest)
		if _, exists := feeds[key]; exists {
			return nil, invalid
		}
		f.Digest = ""
		feeds[key] = f
		seen[f.ID] = true
	}
	return feeds, nil
}

// Check capacity and append in one Redis operation. Never trim pending deliveries.
var enqueue = redis.NewScript(`
if redis.call("XLEN", KEYS[1]) >= 100000 then return 0 end
redis.call("XADD",KEYS[1],"*","event",ARGV[1])
return 1`)

func (c collector) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	if r.URL.Path != "/v1/usage-events" || r.Method != "POST" || r.URL.RawQuery != "" {
		w.WriteHeader(404)
		return
	}
	token := attribution.BearerToken(r.Header, false)
	f, ok := c.feeds[sha256.Sum256([]byte(token))]
	if len(r.Header.Values("Authorization")) != 1 || len(token) < 32 || !ok {
		w.WriteHeader(401)
		return
	}
	if strings.TrimSpace(strings.Split(r.Header.Get("Content-Type"), ";")[0]) != "application/json" {
		w.WriteHeader(415)
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 256<<10))
	if err != nil {
		w.WriteHeader(413)
		return
	}
	var batch []json.RawMessage
	if json.Unmarshal(body, &batch) != nil || len(batch) == 0 || len(batch) > maxBatch {
		w.WriteHeader(400)
		return
	}
	results := make([]string, len(batch))
	ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
	defer cancel()
	for i, raw := range batch {
		payload, err := normalize(raw, f, c.book, time.Now().UTC())
		if err != nil {
			// Only a countable rejection marker can leave the validator.
			payload, _ = json.Marshal(map[string]any{"schema_version": 2, "feed_id": f.ID, "rejected": true})
			results[i] = "rejected"
		} else {
			results[i] = "queued"
		}
		if c.put(ctx, payload) != nil && err == nil {
			results[i] = "retry"
		}
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(results)
}

func strict(raw []byte, dst any) error {
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if dec.Decode(dst) != nil || dec.Decode(new(any)) != io.EOF {
		return errors.New("invalid metadata")
	}
	return nil
}

func start() error {
	feeds, err := configuration(os.Getenv("LWS_FEEDS_JSON"))
	if err != nil {
		return err
	}
	file := os.Getenv("GW_PRICE_BOOK")
	if file == "" {
		file = "prices/v0.1.yaml"
	}
	book, err := pricing.Load(file)
	if err != nil {
		return err
	}
	opts, err := redis.ParseURL(os.Getenv("GW_REDIS_URL"))
	if err != nil {
		return err
	}
	opts.ContextTimeoutEnabled = true
	opts.MaxRetries = -1
	client := redis.NewClient(opts)
	defer client.Close()
	handler := collector{feeds, book, func(ctx context.Context, payload []byte) error {
		n, err := enqueue.Run(ctx, client, []string{stream}, payload).Int()
		if err != nil || n != 1 {
			return errors.New("queue unavailable")
		}
		return nil
	}}
	address := os.Getenv("LWS_COLLECTOR_ADDR")
	if address == "" {
		address = "127.0.0.1:8091"
	}
	host, _, err := net.SplitHostPort(address)
	ip := net.ParseIP(host)
	if err != nil || !ip.IsLoopback() && !ip.IsPrivate() {
		return errors.New("private listen address required")
	}
	var entrypoint http.Handler = handler
	if publicHost, enabled := os.LookupEnv("LWS_RAILWAY_INGEST_HOST"); enabled {
		if opts.TLSConfig == nil || os.Getenv("LWS_COLLECTOR_ADDR") != "" {
			return errors.New("Railway requires TLS Redis and an exclusive port")
		}
		address, entrypoint, err = railwayIngress(publicHost, os.Getenv("PORT"), handler,
			func(ctx context.Context) error { return client.Ping(ctx).Err() })
		if err != nil {
			return err
		}
	}
	server := http.Server{Addr: address, Handler: entrypoint, ReadHeaderTimeout: 3 * time.Second,
		ReadTimeout: 5 * time.Second, WriteTimeout: 8 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 8192,
		ErrorLog: log.New(io.Discard, "", 0)}
	return server.ListenAndServe()
}

func main() {
	if start() != nil {
		log.Print("collector unavailable; check listener, feed configuration, price book and Redis settings")
		os.Exit(1)
	}
}
