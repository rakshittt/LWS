package events

import (
	"errors"
	"time"

	"github.com/redis/go-redis/v9"
)

func RedisClient(redisURL string) (*redis.Client, error) {
	opts, err := redis.ParseURL(redisURL)
	if err != nil {
		return nil, errors.New("invalid GW_REDIS_URL")
	}
	opts.ContextTimeoutEnabled = true
	opts.MaxRetries = -1
	// Upstash TLS endpoints need more headroom than local Redis.
	timeout := time.Second
	if len(redisURL) >= 8 && redisURL[:8] == "rediss://" {
		timeout = 5 * time.Second
	}
	opts.DialTimeout = timeout
	opts.ReadTimeout = timeout
	opts.WriteTimeout = timeout
	return redis.NewClient(opts), nil
}
