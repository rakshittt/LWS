package main

import (
	"context"
	"encoding/hex"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

const feedCacheTTL = 5 * time.Second

type cachedFeed struct {
	feed feed
	ok   bool
	at   time.Time
}

type feedStore struct {
	pool  *pgxpool.Pool
	mu    sync.Mutex
	cache map[[32]byte]cachedFeed
}

func collectorDatabaseURL() string {
	return strings.TrimSpace(os.Getenv("LWS_COLLECTOR_DATABASE_URL"))
}

func openFeedStore(databaseURL string) (*feedStore, error) {
	cfg, err := pgxpool.ParseConfig(databaseURL)
	if err != nil {
		return nil, err
	}
	cfg.MaxConns = 4
	cfg.MinConns = 0
	cfg.MaxConnLifetime = 30 * time.Minute
	pool, err := pgxpool.NewWithConfig(context.Background(), cfg)
	if err != nil {
		return nil, err
	}
	return &feedStore{pool: pool, cache: map[[32]byte]cachedFeed{}}, nil
}

func (s *feedStore) Close() {
	if s != nil && s.pool != nil {
		s.pool.Close()
	}
}

func (s *feedStore) lookup(static map[[32]byte]feed) func(context.Context, [32]byte) (feed, bool) {
	return func(ctx context.Context, digest [32]byte) (feed, bool) {
		if f, ok := static[digest]; ok {
			return f, true
		}
		if s == nil {
			return feed{}, false
		}
		now := time.Now()
		s.mu.Lock()
		if cached, ok := s.cache[digest]; ok && now.Sub(cached.at) < feedCacheTTL {
			s.mu.Unlock()
			return cached.feed, cached.ok
		}
		s.mu.Unlock()

		var found feed
		err := s.pool.QueryRow(ctx, `
			SELECT id, project_id, provider, scope_id
			FROM reporting_feeds
			WHERE token_sha256 = $1
		`, hex.EncodeToString(digest[:])).Scan(&found.ID, &found.Project, &found.Provider, &found.Scope)
		ok := err == nil && validID.MatchString(found.ID) && validID.MatchString(found.Project)
		if ok {
			prefix := map[string]string{"openai": "proj_", "anthropic": "wrkspc_"}[found.Provider]
			ok = prefix != "" && validScope.MatchString(found.Scope) && strings.HasPrefix(found.Scope, prefix)
		}
		s.mu.Lock()
		s.cache[digest] = cachedFeed{feed: found, ok: ok, at: now}
		s.mu.Unlock()
		if !ok {
			return feed{}, false
		}
		return found, true
	}
}
