package collector

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/rs/zerolog"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

const conntrackGuest = "192.0.2.10"

func conntrackFlow(proto, src string, sport, recv, sent int) string {
	meta := func(direction, from, to string, fromPort, toPort, bytes int) string {
		return fmt.Sprintf(`<meta direction="%s"><layer3 protonum="2" protoname="ipv4"><src>%s</src><dst>%s</dst></layer3>`+
			`<layer4 protonum="6" protoname="%s"><sport>%d</sport><dport>%d</dport></layer4>`+
			`<counters><packets>1</packets><bytes>%d</bytes></counters></meta>`,
			direction, from, to, proto, fromPort, toPort, bytes)
	}

	return "<flow>" +
		meta("original", src, conntrackGuest, sport, 3389, recv) +
		meta("reply", conntrackGuest, src, 3389, sport, sent) +
		`<meta direction="independent"><state>ESTABLISHED</state></meta></flow>`
}

func gatherConntrack(t *testing.T, flows ...string) (map[string]map[string]float64, error) {
	dir := t.TempDir()
	rdp := `<?xml version="1.0" encoding="utf-8"?><conntrack>` + strings.Join(flows, "") + "</conntrack>"
	require.NoError(t, os.WriteFile(filepath.Join(dir, "rdp.xml"), []byte(rdp), 0o600))
	arp := fmt.Sprintf(`[{"dst":"%s","lladdr":"52:54:00:00:00:01"}]`, conntrackGuest)
	require.NoError(t, os.WriteFile(filepath.Join(dir, "arp.json"), []byte(arp), 0o600))

	log := zerolog.Nop()
	c := NewConntrack(&log)
	c.dir = dir

	r := prometheus.NewRegistry()
	r.MustRegister(c)
	mfs, err := r.Gather()

	series := map[string]map[string]float64{}
	for _, mf := range mfs {
		if !strings.HasPrefix(mf.GetName(), "isardvdi_conntrack_rdp_") {
			continue
		}
		series[mf.GetName()] = map[string]float64{}
		for _, m := range mf.GetMetric() {
			labels := []string{}
			for _, l := range m.GetLabel() {
				labels = append(labels, l.GetName()+"="+l.GetValue())
			}
			series[mf.GetName()][strings.Join(labels, ",")] = m.GetGauge().GetValue()
		}
	}

	return series, err
}

func TestConntrackAddsUpTheClientsOfTheSameGuest(t *testing.T) {
	assert := assert.New(t)

	series, err := gatherConntrack(t,
		conntrackFlow("tcp", "198.51.100.2", 50000, 100, 1000),
		conntrackFlow("tcp", "198.51.100.3", 50001, 200, 2000),
	)

	assert.NoError(err)
	assert.Equal(map[string]float64{
		"ip=192.0.2.10,mac=52:54:00:00:00:01,port=3389": 300,
	}, series["isardvdi_conntrack_rdp_recv_bytes"])
	assert.Equal(map[string]float64{
		"ip=192.0.2.10,mac=52:54:00:00:00:01,port=3389": 3000,
	}, series["isardvdi_conntrack_rdp_sent_bytes"])
}

func TestConntrackAddsUpTheFlowsOfOneClient(t *testing.T) {
	assert := assert.New(t)

	series, err := gatherConntrack(t,
		conntrackFlow("tcp", "198.51.100.2", 50000, 100, 1000),
		conntrackFlow("udp", "198.51.100.2", 50000, 10, 20),
	)

	assert.NoError(err)
	assert.Equal(map[string]float64{
		"ip=192.0.2.10,mac=52:54:00:00:00:01,port=3389": 110,
	}, series["isardvdi_conntrack_rdp_recv_bytes"])
	assert.Equal(map[string]float64{
		"ip=192.0.2.10,mac=52:54:00:00:00:01,port=3389": 1020,
	}, series["isardvdi_conntrack_rdp_sent_bytes"])
}

func TestConntrackCarriesNoClientAddress(t *testing.T) {
	series, err := gatherConntrack(t, conntrackFlow("tcp", "198.51.100.2", 50000, 100, 1000))

	assert.NoError(t, err)
	for name, byLabels := range series {
		for labels := range byLabels {
			assert.NotContains(t, labels, "198.51.100.2", name)
			assert.NotContains(t, labels, "client", name)
		}
	}
}
