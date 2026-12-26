package credentials

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/redis/go-redis/v9"

	"lws/internal/attribution"
)

const cacheTTL = 60 * time.Second

// Store resolves LWS API keys and BYOK provider secrets from Postgres, with a short Redis cache.
type Store struct {
	Pool  *pgxpool.Pool
	Redis *redis.Client
	Key   []byte
}

type providerCache struct {
	Ciphertext []byte `json:"c"`
	Account    string `json:"a"`
}

type keyCache struct {
	ID        string `json:"id"`
	ProjectID string `json:"project_id"`
	Miss      bool   `json:"miss,omitempty"`
}

func OpenPool(ctx context.Context, databaseURL string) (*pgxpool.Pool, error) {
	cfg, err := pgxpool.ParseConfig(databaseURL)
	if err != nil {
		return nil, errors.New("invalid Postgres connection configuration")
	}
	cfg.MaxConns = 8
	cfg.MinConns = 0
	cfg.MaxConnLifetime = 30 * time.Minute
	return pgxpool.NewWithConfig(ctx, cfg)
}

func (s *Store) LookupKey(ctx context.Context, token string) (attribution.Key, bool) {
	if token == "" || len(token) > 1024 || s == nil || s.Pool == nil {
		return attribution.Key{}, false
	}
	digestHex := DigestHex(token)
	if cached, ok := s.cachedKey(ctx, digestHex); ok {
		if cached.Miss {
			return attribution.Key{}, false
		}
		return attribution.Key{ID: cached.ID, ProjectID: cached.ProjectID}, true
	}
	var id, projectID string
	err := s.Pool.QueryRow(ctx, `
		SELECT id, project_id FROM gateway_api_keys
		WHERE sha256 = $1 AND revoked_at IS NULL
	`, digestHex).Scan(&id, &projectID)
	if err != nil {
		s.cacheKey(ctx, digestHex, keyCache{Miss: true})
		return attribution.Key{}, false
	}
	s.cacheKey(ctx, digestHex, keyCache{ID: id, ProjectID: projectID})
	return attribution.Key{ID: id, ProjectID: projectID}, true
}

func (s *Store) Provider(ctx context.Context, projectID, provider string) (apiKey, account string, err error) {
	if s == nil || s.Pool == nil {
		return "", "", errors.New("credentials store is not configured")
	}
	if provider != "openai" && provider != "anthropic" {
		return "", "", fmt.Errorf("unsupported provider %q", provider)
	}
	if row, ok := s.cachedProvider(ctx, projectID, provider); ok {
		plain, err := Decrypt(row.Ciphertext, s.Key)
		if err != nil {
			return "", "", err
		}
		return plain, row.Account, nil
	}
	var ciphertext []byte
	var providerAccount string
	err = s.Pool.QueryRow(ctx, `
		SELECT ciphertext, provider_account FROM provider_credentials
		WHERE project_id = $1 AND provider = $2
	`, projectID, provider).Scan(&ciphertext, &providerAccount)
	if err != nil {
		return "", "", errors.New("provider credential not configured")
	}
	s.cacheProvider(ctx, projectID, provider, providerCache{Ciphertext: ciphertext, Account: providerAccount})
	plain, err := Decrypt(ciphertext, s.Key)
	if err != nil {
		return "", "", err
	}
	return plain, providerAccount, nil
}

func (s *Store) cachedKey(ctx context.Context, digestHex string) (keyCache, bool) {
	if s.Redis == nil {
		return keyCache{}, false
	}
	raw, err := s.Redis.Get(ctx, "lws:gwkey:"+digestHex).Bytes()
	if err != nil {
		return keyCache{}, false
	}
	var row keyCache
	if json.Unmarshal(raw, &row) != nil {
		return keyCache{}, false
	}
	return row, true
}

func (s *Store) cacheKey(ctx context.Context, digestHex string, row keyCache) {
	if s.Redis == nil {
		return
	}
	raw, err := json.Marshal(row)
	if err != nil {
		return
	}
	_ = s.Redis.Set(ctx, "lws:gwkey:"+digestHex, raw, cacheTTL).Err()
}

func (s *Store) cachedProvider(ctx context.Context, projectID, provider string) (providerCache, bool) {
	if s.Redis == nil {
		return providerCache{}, false
	}
	raw, err := s.Redis.Get(ctx, "lws:cred:"+projectID+":"+provider).Bytes()
	if err != nil {
		return providerCache{}, false
	}
	var row providerCache
	if json.Unmarshal(raw, &row) != nil || len(row.Ciphertext) < 13 {
		return providerCache{}, false
	}
	return row, true
}

func (s *Store) cacheProvider(ctx context.Context, projectID, provider string, row providerCache) {
	if s.Redis == nil {
		return
	}
	raw, err := json.Marshal(row)
	if err != nil {
		return
	}
	_ = s.Redis.Set(ctx, "lws:cred:"+projectID+":"+provider, raw, cacheTTL).Err()
}
