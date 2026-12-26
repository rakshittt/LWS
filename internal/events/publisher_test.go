package events

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

func TestSpoolReplaysAfterRedisOutage(t *testing.T) {
	binary, err := exec.LookPath("redis-server")
	if err != nil {
		t.Skip("redis-server is required for the spool integration test")
	}
	dir, err := os.MkdirTemp("/tmp", "lws-replay-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	socket := filepath.Join(dir, "r.sock")
	client, err := RedisClient("unix://" + socket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = client.Close() })
	spoolDir := filepath.Join(dir, "spool")
	publisher, err := NewPublisher(client, spoolDir)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	publisher.Submit(Attempt{AttemptID: "replayed", SchemaVersion: 1})
	publisher.Close(ctx)
	stored, err := os.ReadDir(spoolDir)
	if err != nil || len(stored) != 1 {
		t.Fatalf("outage did not buffer one event: %v %v", err, stored)
	}

	process := exec.Command(binary, "--port", "0", "--unixsocket", socket, "--save", "", "--appendonly", "no", "--dir", dir)
	if err := process.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_ = process.Process.Signal(os.Interrupt)
		_ = process.Wait()
	})
	publisher, err = NewPublisher(client, spoolDir)
	if err != nil {
		t.Fatal(err)
	}
	defer publisher.Close(ctx)
	for ctx.Err() == nil {
		rows, err := client.XRange(ctx, StreamKey, "-", "+").Result()
		stored, _ := os.ReadDir(spoolDir)
		if err == nil && len(rows) == 1 && len(stored) == 0 {
			raw, ok := rows[0].Values["event"].(string)
			if !ok || !bytes.Contains([]byte(raw), []byte(`"attempt_id":"replayed"`)) {
				t.Fatal("replay changed the event")
			}
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatal("buffered attempt was not replayed after Redis started")
}
