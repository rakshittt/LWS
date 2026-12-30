package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"
)

func TestStaticFeedLookupWinsOverDatabase(t *testing.T) {
	token := "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	digest := sha256.Sum256([]byte(token))
	static := map[[32]byte]feed{
		digest: {ID: "json-feed", Project: "pilot", Provider: "openai", Scope: "proj_fixture"},
	}
	lookup := (*feedStore)(nil).lookup(static)
	got, ok := lookup(context.Background(), digest)
	if !ok || got.ID != "json-feed" {
		t.Fatalf("expected static feed, got %+v %v", got, ok)
	}
	if _, ok := lookup(context.Background(), sha256.Sum256([]byte("missing-token-value-32chars!!"))); ok {
		t.Fatal("unknown token must miss")
	}
}

func TestCollectorDatabaseURLIgnoresGenericDatabaseURL(t *testing.T) {
	t.Setenv("DATABASE_URL", "postgresql://owner:secret@db.example/lws")
	t.Setenv("LWS_COLLECTOR_DATABASE_URL", "")
	if collectorDatabaseURL() != "" {
		t.Fatal("collector must not fall back to DATABASE_URL")
	}
	t.Setenv("LWS_COLLECTOR_DATABASE_URL", " postgresql://collector@db.example/lws ")
	if collectorDatabaseURL() != "postgresql://collector@db.example/lws" {
		t.Fatalf("got %q", collectorDatabaseURL())
	}
}

func TestDatabaseFeedLookup(t *testing.T) {
	admin := strings.TrimSpace(os.Getenv("LWS_COLLECTOR_TEST_DATABASE_URL"))
	if admin == "" {
		admin = "postgresql:///postgres"
	}
	name := "lws_feed_lookup_" + hex.EncodeToString([]byte(time.Now().Format("150405000")))
	if out, err := exec.Command("psql", admin, "-v", "ON_ERROR_STOP=1", "-c", "CREATE DATABASE "+name).CombinedOutput(); err != nil {
		t.Skipf("local Postgres unavailable: %s", out)
	}
	t.Cleanup(func() {
		_ = exec.Command("psql", admin, "-v", "ON_ERROR_STOP=1", "-c", "DROP DATABASE IF EXISTS "+name).Run()
	})
	dbURL := "postgresql:///" + name
	if i := strings.LastIndex(admin, "/"); i >= 0 && !strings.HasSuffix(admin, "/postgres") {
		dbURL = admin[:i+1] + name
	}
	schema := `
		CREATE TABLE reporting_feeds (
			id text PRIMARY KEY,
			project_id text NOT NULL,
			provider text NOT NULL,
			scope_id text NOT NULL,
			token_sha256 text
		);`
	if out, err := exec.Command("psql", dbURL, "-v", "ON_ERROR_STOP=1", "-c", schema).CombinedOutput(); err != nil {
		t.Fatalf("schema: %s", out)
	}
	token := "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
	digest := sha256.Sum256([]byte(token))
	insert := "INSERT INTO reporting_feeds VALUES ('sdk01','pilot','openai','proj_fixture','" + hex.EncodeToString(digest[:]) + "')"
	if out, err := exec.Command("psql", dbURL, "-v", "ON_ERROR_STOP=1", "-c", insert).CombinedOutput(); err != nil {
		t.Fatalf("insert: %s", out)
	}
	store, err := openFeedStore(dbURL)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	lookup := store.lookup(map[[32]byte]feed{})
	got, ok := lookup(context.Background(), digest)
	if !ok || got.ID != "sdk01" || got.Project != "pilot" || got.Scope != "proj_fixture" {
		t.Fatalf("expected database feed, got %+v %v", got, ok)
	}
	if _, ok := lookup(context.Background(), sha256.Sum256([]byte("cccccccccccccccccccccccccccccccc"))); ok {
		t.Fatal("unknown digest must miss")
	}
}
