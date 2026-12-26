package pricing

import "testing"

func TestLongContextBatchAndCacheWrites(t *testing.T) {
	book, err := Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	for _, test := range []struct {
		model, provider, tier string
		usage                 Usage
		want                  int64
		longContext           bool
	}{
		{"claude-haiku-5-5", "anthropic", "default", Usage{Input: 100000, CacheRead: 99000, CacheWrite5m: 500, CacheWrite1h: 400, Output: 10}, 1_147_500_000, false},
		{"claude-haiku-5-5", "anthropic", "default", Usage{Input: 100001, CacheRead: 99000, CacheWrite5m: 500, CacheWrite1h: 400, Output: 10}, 5_738_000_000, true},
		{"gpt-5.4-mini", "openai", "batch", Usage{Input: 9, CacheRead: 1, Output: 1}, 5_287_500, false},
		{"gpt-6.2-sol", "openai", "default", Usage{Input: 12000, CacheRead: 4000, CacheWrite30m: 3000, CacheWrite12h: 4000}, 29_900_000_000, false},
	} {
		t.Run(test.model+"/"+test.tier, func(t *testing.T) {
			got := book.Cost(test.provider, test.model, test.tier, &test.usage)
			if got.PicoUSD == nil || *got.PicoUSD != test.want {
				if got.PicoUSD == nil {
					t.Fatalf("unpriced usage: %s", got.Status)
				}
				t.Fatalf("amount = %d; want %d", *got.PicoUSD, test.want)
			}
			if got.Evidence == nil || got.Evidence.LongContext != test.longContext {
				t.Fatalf("unexpected rate evidence: %+v", got.Evidence)
			}
		})
	}
}

func TestAutoTierReservationCoversFastAndRejectsUnknownTier(t *testing.T) {
	book, err := Load("../../prices/v0.1.yaml")
	if err != nil {
		t.Fatal(err)
	}
	standard, ok := book.MaxCost("openai", "gpt-5.4-mini", "default", 1, 1, book.EffectiveFrom)
	if !ok || standard != 300_004_500_000 {
		t.Fatalf("default reserve is wrong: %d", standard)
	}
	auto, ok := book.MaxCost("openai", "gpt-5.4-mini", "auto", 1, 1, book.EffectiveFrom)
	if !ok || auto != 2*standard {
		t.Fatalf("auto reserve does not cover Fast: %d", auto)
	}
	if _, ok := book.MaxCost("openai", "gpt-6.2-sol", "auto", 1, 1, book.EffectiveFrom); ok {
		t.Fatal("auto must reject when an applicable tier has no supported price")
	}
}
