// Package rttstats keeps a bounded per-connection summary of round-trip time samples.
package rttstats

import (
	"math/rand/v2"
	"slices"
	"sync"
	"time"
)

const (
	// MaxRTT is the largest round-trip time accepted as a real sample.
	MaxRTT = 60 * time.Second
	// DefaultReservoir is the number of samples kept to estimate the median.
	DefaultReservoir = 4096
)

// Valid reports whether d is a plausible round-trip time.
func Valid(d time.Duration) bool {
	return d >= 0 && d <= MaxRTT
}

// Summary accumulates round-trip times; it is safe for concurrent use.
type Summary struct {
	mu        sync.Mutex
	reservoir []time.Duration
	size      int
	count     int
	rejected  int
	min       time.Duration
	max       time.Duration
}

// New returns a Summary that keeps at most size samples for the median.
func New(size int) *Summary {
	if size <= 0 {
		size = DefaultReservoir
	}
	return &Summary{size: size}
}

// Add records d and reports whether it was accepted.
func (s *Summary) Add(d time.Duration) bool {
	s.mu.Lock()
	defer s.mu.Unlock()

	if !Valid(d) {
		s.rejected += 1
		return false
	}

	s.count += 1
	if s.count == 1 || d < s.min {
		s.min = d
	}
	if d > s.max {
		s.max = d
	}

	if len(s.reservoir) < s.size {
		s.reservoir = append(s.reservoir, d)
	} else if i := rand.IntN(s.count); i < s.size {
		s.reservoir[i] = d
	}

	return true
}

// Snapshot is a point-in-time view of a Summary.
type Snapshot struct {
	Count    int
	Rejected int
	Min      time.Duration
	Median   time.Duration
	Max      time.Duration
}

// Snapshot returns the current figures; the median is exact while Count does not exceed the reservoir size.
func (s *Summary) Snapshot() Snapshot {
	s.mu.Lock()
	defer s.mu.Unlock()

	snap := Snapshot{Count: s.count, Rejected: s.rejected, Min: s.min, Max: s.max}
	if len(s.reservoir) == 0 {
		return snap
	}

	sorted := slices.Clone(s.reservoir)
	slices.Sort(sorted)
	n := len(sorted)
	if n%2 == 1 {
		snap.Median = sorted[n/2]
	} else {
		snap.Median = (sorted[n/2-1] + sorted[n/2]) / 2
	}

	return snap
}

// Buckets returns histogram bounds every 20 ms up to 1 s, in seconds.
func Buckets() []float64 {
	b := make([]float64, 0, 50)
	for i := range 50 {
		b = append(b, float64((i+1)*20)/1000)
	}

	return b
}

// Ms converts d to milliseconds for log fields.
func Ms(d time.Duration) float64 {
	return float64(d.Microseconds()) / 1000
}
