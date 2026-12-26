package events

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"sync"
	"sync/atomic"
	"time"

	"github.com/redis/go-redis/v9"
)

const StreamKey = "lws:attempts"

const queueCapacity = 4096
const streamCapacity = 100_000

var appendAttempt = redis.NewScript(`
if redis.call('XLEN', KEYS[1]) >= tonumber(ARGV[1]) then return 0 end
redis.call('XADD', KEYS[1], '*', 'event', ARGV[2])
return 1
`)

type Publisher struct {
	redis   *redis.Client
	spool   *spool
	queue   chan Attempt
	stop    chan struct{}
	done    chan struct{}
	lock    sync.RWMutex
	closed  bool
	dropped atomic.Uint64
}

func NewPublisher(client *redis.Client, spoolDir string) (*Publisher, error) {
	pending, err := openSpool(spoolDir)
	if err != nil {
		return nil, errors.New("could not open metadata spool")
	}
	p := &Publisher{
		redis: client, spool: pending, queue: make(chan Attempt, queueCapacity),
		stop: make(chan struct{}), done: make(chan struct{}),
	}
	go p.run()
	return p, nil
}

func (p *Publisher) Submit(event Attempt) {
	p.lock.RLock()
	defer p.lock.RUnlock()
	if !p.closed {
		select {
		case p.queue <- event:
			return
		default:
		}
	}
	p.reportDrop()
}

func (p *Publisher) Close(ctx context.Context) {
	p.lock.Lock()
	if !p.closed {
		p.closed = true
		close(p.stop)
	}
	p.lock.Unlock()
	select {
	case <-p.done:
	case <-ctx.Done():
		slog.Warn("usage queue did not drain before shutdown")
	}
}

func (p *Publisher) QueueStats() (depth int, dropped uint64) {
	return len(p.queue), p.dropped.Load()
}

func (p *Publisher) reportDrop() {
	n := p.dropped.Add(1)
	if n&(n-1) == 0 {
		slog.Warn("usage event dropped", "dropped_total", n)
	}
}

func (p *Publisher) run() {
	defer close(p.done)
	ticker := time.NewTicker(250 * time.Millisecond)
	defer ticker.Stop()
	var nextTrial time.Time
	for {
		select {
		case event := <-p.queue:
			raw, err := json.Marshal(event)
			if err != nil {
				p.reportDrop()
				continue
			}
			if len(p.spool.entries) == 0 && !time.Now().Before(nextTrial) {
				if p.append(raw) {
					continue
				}
				nextTrial = time.Now().Add(time.Second)
				slog.Warn("usage stream unavailable or full; buffering metadata")
			}
			p.save(raw)
		case <-ticker.C:
			if time.Now().Before(nextTrial) || len(p.spool.entries) == 0 {
				continue
			}
			for range 64 {
				if len(p.spool.entries) == 0 || !p.replayOne() {
					break
				}
			}
			if len(p.spool.entries) > 0 {
				nextTrial = time.Now().Add(time.Second)
			}
		case <-p.stop:
			tryRedis := len(p.spool.entries) == 0 && !time.Now().Before(nextTrial)
			for {
				select {
				case event := <-p.queue:
					raw, err := json.Marshal(event)
					if err != nil {
						p.reportDrop()
						continue
					}
					if tryRedis && p.append(raw) {
						continue
					}
					tryRedis = false
					p.save(raw)
				default:
					return
				}
			}
		}
	}
}

func (p *Publisher) save(raw []byte) {
	if p.spool.put(raw) != nil {
		p.reportDrop()
	}
}

func (p *Publisher) append(raw []byte) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	added, err := appendAttempt.Run(ctx, p.redis, []string{StreamKey}, streamCapacity, raw).Int()
	return err == nil && added == 1
}

func (p *Publisher) replayOne() bool {
	raw, err := p.spool.peek()
	if err != nil || !p.append(raw) || p.spool.removeFirst() != nil {
		return false
	}
	return true
}
