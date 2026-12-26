package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"lws/internal/attribution"
	"lws/internal/budget"
	"lws/internal/credentials"
	"lws/internal/events"
	"lws/internal/pricing"
	"lws/internal/proxy"
)

func env(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}
	return fallback
}

func saasMode() bool {
	switch strings.ToLower(os.Getenv("LWS_MODE")) {
	case "saas", "cloud", "hosted":
		return true
	default:
		return false
	}
}

func upstream(provider, defaultOrigin string, requireKey bool) (proxy.Upstream, error) {
	apiKey := os.Getenv(provider + "_API_KEY")
	if apiKey == "" && requireKey {
		return proxy.Upstream{}, nil
	}
	if apiKey == "" && !requireKey {
		// SaaS: still bind the public origin so BYOK can forward.
		origin, err := url.Parse(env("GW_"+provider+"_URL", defaultOrigin))
		if err != nil || origin.Host == "" || origin.User != nil || origin.RawQuery != "" ||
			(origin.Path != "" && origin.Path != "/") || origin.Fragment != "" ||
			(origin.Scheme != "https" && origin.Scheme != "http") {
			return proxy.Upstream{}, errors.New("GW_" + provider + "_URL must be an HTTP origin")
		}
		return proxy.Upstream{Origin: origin, Account: env("GW_"+provider+"_ACCOUNT", "default")}, nil
	}
	origin, err := url.Parse(env("GW_"+provider+"_URL", defaultOrigin))
	if err != nil || origin.Host == "" || origin.User != nil || origin.RawQuery != "" ||
		(origin.Path != "" && origin.Path != "/") || origin.Fragment != "" ||
		(origin.Scheme != "https" && origin.Scheme != "http") {
		return proxy.Upstream{}, errors.New("GW_" + provider + "_URL must be an HTTP origin")
	}
	return proxy.Upstream{Origin: origin, APIKey: apiKey, Account: env("GW_"+provider+"_ACCOUNT", "default")}, nil
}

func run() error {
	saas := saasMode()
	databaseURL := os.Getenv("DATABASE_URL")
	if databaseURL == "" {
		databaseURL = os.Getenv("LWS_SAAS_DATABASE_URL")
	}
	var store *credentials.Store
	if saas || databaseURL != "" {
		if databaseURL == "" {
			return errors.New("set DATABASE_URL for SaaS / BYOK credential lookup")
		}
		key, err := credentials.LoadKey()
		if err != nil {
			return err
		}
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		pool, err := credentials.OpenPool(ctx, databaseURL)
		if err != nil {
			return err
		}
		store = &credentials.Store{Pool: pool, Key: key}
	}
	keys, err := attribution.LoadKeysOptional(os.Getenv("GW_KEYS_JSON"), os.Getenv("GW_API_KEY"), store != nil)
	if err != nil {
		return err
	}
	book, err := pricing.Load(env("GW_PRICE_BOOK", "prices/v0.1.yaml"))
	if err != nil {
		return errors.New("failed to load price book")
	}
	requireEnvKey := !saas
	openAI, err := upstream("OPENAI", "https://api.openai.com", requireEnvKey)
	if err != nil {
		return err
	}
	anthropic, err := upstream("ANTHROPIC", "https://api.anthropic.com", requireEnvKey)
	if err != nil {
		return err
	}
	compatible, err := loadCompatibleRoutes(os.Getenv("GW_COMPAT_ROUTES_FILE"), os.LookupEnv)
	if err != nil {
		return err
	}
	if openAI.Origin == nil && anthropic.Origin == nil && len(compatible) == 0 {
		return errors.New("set a native provider API key, enable SaaS BYOK origins, or configure GW_COMPAT_ROUTES_FILE")
	}
	policies, err := budget.LoadPolicies(os.Getenv("GW_BUDGETS_FILE"))
	if err != nil {
		return err
	}
	fingerprintKey := []byte(os.Getenv("GW_LOOP_HMAC_KEY"))
	for _, policy := range policies {
		if policy.Repeat > 0 && len(fingerprintKey) < 32 {
			return errors.New("repeat detection needs a GW_LOOP_HMAC_KEY of at least 32 bytes")
		}
	}
	gate := &budget.Gate{
		Book: book, Policies: policies, FingerprintKey: fingerprintKey, Timeout: 8 * time.Millisecond,
	}
	var publisher *events.Publisher
	if redisURL := os.Getenv("GW_REDIS_URL"); redisURL != "" {
		gate.Redis, err = events.RedisClient(redisURL)
		if err != nil {
			return err
		}
		defer gate.Redis.Close()
		gate.RequireLedger = true
		publisher, err = events.NewPublisher(gate.Redis, env("GW_SPOOL_DIR", ".local/spool"))
		if err != nil {
			return err
		}
		defer func() {
			drain, cancel := context.WithTimeout(context.Background(), 10*time.Second)
			defer cancel()
			publisher.Close(drain)
		}()
		if store != nil {
			store.Redis = gate.Redis
		}
	}
	var lookup attribution.Lookup
	if store != nil {
		lookup = func(token string) (attribution.Key, bool) {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			return store.LookupKey(ctx, token)
		}
	}
	gateway := &proxy.Gateway{
		OpenAI: openAI, Anthropic: anthropic, Compatible: compatible,
		Keys: keys, Lookup: lookup, Credentials: store, DevFallback: !saas,
		Book: book, Client: proxy.Client(), Budget: gate, TagKey: []byte(os.Getenv("GW_TAG_HMAC_KEY")),
		Ready: func(ctx context.Context) error {
			if store != nil && store.Pool != nil {
				if err := store.Pool.Ping(ctx); err != nil {
					return err
				}
			}
			if gate.Redis != nil {
				if err := gate.Redis.Ping(ctx).Err(); err != nil {
					return err
				}
			}
			return nil
		},
		Record: func(event events.Attempt) {
			if publisher != nil {
				publisher.Submit(event)
			}
			if event.Reservation != nil {
				if event.Reservation.State != "settled" {
					slog.Warn("budget settlement", "attempt_id", event.AttemptID, "state", event.Reservation.State)
				}
				for _, id := range event.Reservation.SoftBudgets {
					slog.Info("budget soft limit", "budget_id", id)
				}
			}
			slog.Debug("attempt finished", "attempt_id", event.AttemptID, "provider", event.Provider,
				"status", event.Status, "cost_status", event.Quote.Status)
		},
	}
	listen := env("GW_LISTEN", "127.0.0.1:8080")
	if saas && os.Getenv("GW_LISTEN") == "" {
		listen = "0.0.0.0:8080"
	}
	server := &http.Server{
		Addr: listen, Handler: gatewayHandler(gateway, publisher, gate.Redis, os.Getenv("GW_METRICS_TOKEN")),
		ReadHeaderTimeout: 5 * time.Second, ReadTimeout: time.Minute, IdleTimeout: 2 * time.Minute,
	}
	stop, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	result := make(chan error, 1)
	go func() { result <- server.ListenAndServe() }()
	select {
	case err := <-result:
		return err
	case <-stop.Done():
		drain, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		return server.Shutdown(drain)
	}
}

func main() {
	if os.Getenv("GW_DEBUG") == "1" {
		slog.SetLogLoggerLevel(slog.LevelDebug)
	}
	if err := run(); err != nil {
		slog.Error("gateway stopped", "error", err.Error())
		os.Exit(1)
	}
}
