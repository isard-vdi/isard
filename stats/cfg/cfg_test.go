package cfg_test

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"gitlab.com/isard/isardvdi/stats/cfg"
)

func TestNewReadsLokiThroughTheMonitorGate(t *testing.T) {
	assert := assert.New(t)

	t.Setenv("LOKI_ADDRESS", "")
	t.Setenv("MONITOR_READ_USER", "isard-reader")
	t.Setenv("MONITOR_READ_PASSWORD", "reader-password")

	auth := cfg.New().Collectors.IsardVDIAuthentication

	assert.Equal("http://isard-monitor-gate:8427", auth.LokiAddress)
	assert.Equal("isard-reader", auth.LokiUsername)
	assert.Equal("reader-password", auth.LokiPassword)
}
