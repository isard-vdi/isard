package rttstats_test

import (
	"testing"
	"time"

	"gitlab.com/isard/isardvdi/pkg/rttstats"

	"github.com/stretchr/testify/assert"
)

func TestValid(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	cases := map[string]struct {
		RTT      time.Duration
		Expected bool
	}{
		"should accept zero": {
			RTT:      0,
			Expected: true,
		},
		"should accept a normal rtt": {
			RTT:      150 * time.Millisecond,
			Expected: true,
		},
		"should accept the maximum": {
			RTT:      60 * time.Second,
			Expected: true,
		},
		"should reject if negative": {
			RTT:      -time.Microsecond,
			Expected: false,
		},
		"should reject if above the maximum": {
			RTT:      60*time.Second + time.Microsecond,
			Expected: false,
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			assert.Equal(tc.Expected, rttstats.Valid(tc.RTT))
		})
	}
}

func TestSummarySnapshot(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	cases := map[string]struct {
		Size             int
		Samples          []time.Duration
		ExpectedAccepted []bool
		Expected         rttstats.Snapshot
	}{
		"should work as expected": {
			Samples:          []time.Duration{30 * time.Millisecond, 10 * time.Millisecond, 200 * time.Millisecond, 20 * time.Millisecond, 40 * time.Millisecond},
			ExpectedAccepted: []bool{true, true, true, true, true},
			Expected: rttstats.Snapshot{
				Count:  5,
				Min:    10 * time.Millisecond,
				Median: 30 * time.Millisecond,
				Max:    200 * time.Millisecond,
			},
		},
		"should average the two middle samples if the count is even": {
			Samples:          []time.Duration{40 * time.Millisecond, 10 * time.Millisecond, 20 * time.Millisecond, 30 * time.Millisecond},
			ExpectedAccepted: []bool{true, true, true, true},
			Expected: rttstats.Snapshot{
				Count:  4,
				Min:    10 * time.Millisecond,
				Median: 25 * time.Millisecond,
				Max:    40 * time.Millisecond,
			},
		},
		"should return zeros if there are no samples": {
			Expected: rttstats.Snapshot{},
		},
		"should count invalid samples as rejected and leave them out": {
			Samples:          []time.Duration{-time.Second, 2 * time.Minute, 5 * time.Millisecond},
			ExpectedAccepted: []bool{false, false, true},
			Expected: rttstats.Snapshot{
				Count:    1,
				Rejected: 2,
				Min:      5 * time.Millisecond,
				Median:   5 * time.Millisecond,
				Max:      5 * time.Millisecond,
			},
		},
		"should compute the median over the kept samples if the reservoir is full": {
			Size:             2,
			Samples:          []time.Duration{7 * time.Millisecond, 7 * time.Millisecond, 7 * time.Millisecond, 7 * time.Millisecond},
			ExpectedAccepted: []bool{true, true, true, true},
			Expected: rttstats.Snapshot{
				Count:  4,
				Min:    7 * time.Millisecond,
				Median: 7 * time.Millisecond,
				Max:    7 * time.Millisecond,
			},
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			s := rttstats.New(tc.Size)

			accepted := []bool{}
			for _, d := range tc.Samples {
				accepted = append(accepted, s.Add(d))
			}

			if tc.ExpectedAccepted != nil {
				assert.Equal(tc.ExpectedAccepted, accepted)
			}
			assert.Equal(tc.Expected, s.Snapshot())
		})
	}
}

func TestSummaryReservoirBounded(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	s := rttstats.New(8)
	for i := range 1000 {
		s.Add(time.Duration(i+1) * time.Millisecond)
	}

	snap := s.Snapshot()
	assert.Equal(1000, snap.Count)
	assert.Equal(time.Millisecond, snap.Min)
	assert.Equal(time.Second, snap.Max)
	assert.GreaterOrEqual(snap.Median, snap.Min)
	assert.LessOrEqual(snap.Median, snap.Max)
}

func TestBuckets(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	b := rttstats.Buckets()
	assert.Len(b, 50)
	assert.Equal(0.02, b[0])
	assert.Equal(0.06, b[2])
	assert.Equal(1.0, b[49])
}

func TestMs(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	assert.Equal(150.25, rttstats.Ms(150250*time.Microsecond))
}
