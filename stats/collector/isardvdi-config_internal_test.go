package collector

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	apiv4 "gitlab.com/isard/isardvdi/pkg/gen/oas/apiv4"
	"gitlab.com/isard/isardvdi/pkg/log"

	"github.com/prometheus/client_golang/prometheus/testutil"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func configAPI() map[string]string {
	return map[string]string{
		"/api/v4/item/recycle-bin/system/cutoff-time":   `{"recycle_bin_cuttoff_time": 0}`,
		"/api/v4/item/recycle-bin/old-entries/config":   `{"max_time": null, "action": "delete"}`,
		"/api/v4/item/recycle-bin/config/delete-action": `"move"`,
		"/api/v4/items/recycle-bin/status":              `{"total": 4, "by_status": {"recycled": 3, "deleting": 1}}`,
		"/api/v4/admin/items/table/desktops_priority":   `[{"id": "a", "name": "default", "op": "shutdown", "shutdown": {"server": false, "max": 240}}, {"id": "b", "name": "lab", "op": "shutdown", "shutdown": {"max": 30}}, {"id": "c", "name": "off", "op": "shutdown", "shutdown": false}]`,
		"/api/v4/admin/items/table/unused_item_timeout": `[{"id": "a", "cutoff_time": 6}, {"id": "b", "cutoff_time": null}]`,
		"/api/v4/admin/items/scheduler/jobs/system":     `[{"id": "x", "name": "consolidate consumptions", "kind": "cron", "next_run_time": 1765400000}]`,
		"/api/v4/admin/items/table/usage_parameter":     `[{"id": "p1"}, {"id": "p2"}]`,
		"/api/v4/admin/items/table/usage_limit":         `[]`,
		"/api/v4/admin/items/table/usage_credit":        `[{"id": "c1"}]`,
		"/api/v4/admin/items/table/usage_grouping":      `[]`,
		"/api/v4/admin/items/table/qos_net":             `[{"id": "unlimited"}, {"id": "limit1M"}]`,
		"/api/v4/admin/items/table/qos_disk":            `[{"id": "slow"}]`,
		"/api/v4/admin/items/table/interfaces":          `[{"id": "default", "qos_id": false}, {"id": "lab", "kind": "ovs", "qos_id": "limit1M", "lab_opts": {"mac_spoofing": true, "stp_bpdu": false, "unicast_rate": 10000}}]`,
		"/api/v4/admin/items/table/storage_pool":        `[{"id": "00000000-0000-0000-0000-000000000000", "qos_disk_id": null}]`,
		"/api/v4/maintenance/status":                    `{"enabled": true}`,
		"/api/v4/admin/items/table/categories":          `[{"id": "default", "maintenance": false}, {"id": "c2", "maintenance": true}]`,
	}
}

type staticToken string

func (s staticToken) HTTPBearer(context.Context, string) (apiv4.HTTPBearer, error) {
	return apiv4.HTTPBearer{Token: string(s)}, nil
}

func newConfigCollector(t *testing.T, routes map[string]string, calls *atomic.Int64) *IsardVDIConfig {
	t.Helper()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		body, ok := routes[r.URL.Path]
		if !ok {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusInternalServerError)
			_, _ = w.Write([]byte(`{"error": "internal_server", "msg": "boom"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(srv.Close)

	cli, err := apiv4.NewClient(srv.URL, staticToken("a-token"))
	require.NoError(t, err)

	return NewIsardVDIConfig(t.Context(), log.New("test", "debug"), cli)
}

func TestIsardVDIConfigCollect(t *testing.T) {
	t.Parallel()

	cases := map[string]struct {
		Routes   func(map[string]string)
		Metric   string
		Expected string
	}{
		"should export a cutoff of 0 as unrecoverable": {
			Metric: "isardvdi_isardvdi_api_recycle_bin_cutoff_seconds",
			Expected: `
# HELP isardvdi_isardvdi_api_recycle_bin_cutoff_seconds Time a deleted item stays recoverable in the recycle bin; 0 means it cannot be recovered
# TYPE isardvdi_isardvdi_api_recycle_bin_cutoff_seconds gauge
isardvdi_isardvdi_api_recycle_bin_cutoff_seconds 0
`,
		},
		"should export the cutoff in seconds": {
			Routes: func(r map[string]string) {
				r["/api/v4/item/recycle-bin/system/cutoff-time"] = `{"recycle_bin_cuttoff_time": 24}`
			},
			Metric: "isardvdi_isardvdi_api_recycle_bin_cutoff_seconds",
			Expected: `
# HELP isardvdi_isardvdi_api_recycle_bin_cutoff_seconds Time a deleted item stays recoverable in the recycle bin; 0 means it cannot be recovered
# TYPE isardvdi_isardvdi_api_recycle_bin_cutoff_seconds gauge
isardvdi_isardvdi_api_recycle_bin_cutoff_seconds 86400
`,
		},
		"should export the max time of old entries in seconds": {
			Routes: func(r map[string]string) {
				r["/api/v4/item/recycle-bin/old-entries/config"] = `{"max_time": 720, "action": "delete"}`
			},
			Metric: "isardvdi_isardvdi_api_recycle_bin_old_entries_max_time_seconds",
			Expected: `
# HELP isardvdi_isardvdi_api_recycle_bin_old_entries_max_time_seconds Age after which old recycle bin entries are processed; absent if unset
# TYPE isardvdi_isardvdi_api_recycle_bin_old_entries_max_time_seconds gauge
isardvdi_isardvdi_api_recycle_bin_old_entries_max_time_seconds 2.592e+06
`,
		},
		"should export the action for old entries": {
			Metric: "isardvdi_isardvdi_api_recycle_bin_old_entries_action",
			Expected: `
# HELP isardvdi_isardvdi_api_recycle_bin_old_entries_action Action configured for old recycle bin entries
# TYPE isardvdi_isardvdi_api_recycle_bin_old_entries_action gauge
isardvdi_isardvdi_api_recycle_bin_old_entries_action{type="delete"} 1
`,
		},
		"should export the delete action": {
			Metric: "isardvdi_isardvdi_api_recycle_bin_delete_action",
			Expected: `
# HELP isardvdi_isardvdi_api_recycle_bin_delete_action Action configured when an item is deleted
# TYPE isardvdi_isardvdi_api_recycle_bin_delete_action gauge
isardvdi_isardvdi_api_recycle_bin_delete_action{type="move"} 1
`,
		},
		"should export the recycle bin items by status": {
			Metric: "isardvdi_isardvdi_api_recycle_bin_items",
			Expected: `
# HELP isardvdi_isardvdi_api_recycle_bin_items Recycle bin entries by status
# TYPE isardvdi_isardvdi_api_recycle_bin_items gauge
isardvdi_isardvdi_api_recycle_bin_items{status="deleting"} 1
isardvdi_isardvdi_api_recycle_bin_items{status="recycled"} 3
`,
		},
		"should export the default shutdown in seconds": {
			Metric: "isardvdi_isardvdi_api_desktops_priority_default_shutdown_seconds",
			Expected: `
# HELP isardvdi_isardvdi_api_desktops_priority_default_shutdown_seconds Maximum run time of the default desktop shutdown rule; 0 means it does not shut desktops down
# TYPE isardvdi_isardvdi_api_desktops_priority_default_shutdown_seconds gauge
isardvdi_isardvdi_api_desktops_priority_default_shutdown_seconds 14400
`,
		},
		"should count the shutdown rules by range, ignoring the ones that do not shut down": {
			Metric: "isardvdi_isardvdi_api_desktops_priority_shutdown_rules",
			Expected: `
# HELP isardvdi_isardvdi_api_desktops_priority_shutdown_rules Desktop shutdown rules by range of their maximum run time
# TYPE isardvdi_isardvdi_api_desktops_priority_shutdown_rules gauge
isardvdi_isardvdi_api_desktops_priority_shutdown_rules{range="1-4h"} 0
isardvdi_isardvdi_api_desktops_priority_shutdown_rules{range="4-24h"} 1
isardvdi_isardvdi_api_desktops_priority_shutdown_rules{range="<1h"} 1
isardvdi_isardvdi_api_desktops_priority_shutdown_rules{range=">24h"} 0
`,
		},
		"should export 0 when the default rule does not shut down": {
			Routes: func(r map[string]string) {
				r["/api/v4/admin/items/table/desktops_priority"] = `[{"id": "a", "name": "default", "op": "shutdown", "shutdown": false}]`
			},
			Metric: "isardvdi_isardvdi_api_desktops_priority_default_shutdown_seconds",
			Expected: `
# HELP isardvdi_isardvdi_api_desktops_priority_default_shutdown_seconds Maximum run time of the default desktop shutdown rule; 0 means it does not shut desktops down
# TYPE isardvdi_isardvdi_api_desktops_priority_default_shutdown_seconds gauge
isardvdi_isardvdi_api_desktops_priority_default_shutdown_seconds 0
`,
		},
		"should count the unused item rules by state": {
			Metric: "isardvdi_isardvdi_api_unused_item_timeout_rules",
			Expected: `
# HELP isardvdi_isardvdi_api_unused_item_timeout_rules Rules that send unused items to the recycle bin
# TYPE isardvdi_isardvdi_api_unused_item_timeout_rules gauge
isardvdi_isardvdi_api_unused_item_timeout_rules{state="disabled"} 1
isardvdi_isardvdi_api_unused_item_timeout_rules{state="enabled"} 1
`,
		},
		"should export the usage consolidation job and its next run": {
			Metric: "isardvdi_isardvdi_api_usage_consolidation_next_run_timestamp_seconds",
			Expected: `
# HELP isardvdi_isardvdi_api_usage_consolidation_next_run_timestamp_seconds Next run of the usage consolidation job
# TYPE isardvdi_isardvdi_api_usage_consolidation_next_run_timestamp_seconds gauge
isardvdi_isardvdi_api_usage_consolidation_next_run_timestamp_seconds 1.7654e+09
`,
		},
		"should export 0 when the usage consolidation job is missing": {
			Routes: func(r map[string]string) {
				r["/api/v4/admin/items/scheduler/jobs/system"] = `[{"id": "y", "name": "recycle bin delete", "kind": "cron"}]`
			},
			Metric: "isardvdi_isardvdi_api_usage_consolidation_job",
			Expected: `
# HELP isardvdi_isardvdi_api_usage_consolidation_job Whether the usage consolidation job is scheduled
# TYPE isardvdi_isardvdi_api_usage_consolidation_job gauge
isardvdi_isardvdi_api_usage_consolidation_job 0
`,
		},
		"should count the usage definitions": {
			Metric: "isardvdi_isardvdi_api_usage_definitions",
			Expected: `
# HELP isardvdi_isardvdi_api_usage_definitions Usage parameters, limits, credits and groupings defined
# TYPE isardvdi_isardvdi_api_usage_definitions gauge
isardvdi_isardvdi_api_usage_definitions{type="credit"} 1
isardvdi_isardvdi_api_usage_definitions{type="grouping"} 0
isardvdi_isardvdi_api_usage_definitions{type="limit"} 0
isardvdi_isardvdi_api_usage_definitions{type="parameter"} 2
`,
		},
		"should export where each QoS profile is applied, and the unused ones as none": {
			Metric: "isardvdi_isardvdi_api_qos_profile_uses",
			Expected: `
# HELP isardvdi_isardvdi_api_qos_profile_uses Places where a QoS profile is applied; 0 means defined and unused
# TYPE isardvdi_isardvdi_api_qos_profile_uses gauge
isardvdi_isardvdi_api_qos_profile_uses{kind="interface",name="limit1M",type="net"} 1
isardvdi_isardvdi_api_qos_profile_uses{kind="none",name="slow",type="disk"} 0
isardvdi_isardvdi_api_qos_profile_uses{kind="none",name="unlimited",type="net"} 0
`,
		},
		"should export the disk QoS of a storage pool": {
			Routes: func(r map[string]string) {
				r["/api/v4/admin/items/table/storage_pool"] = `[{"id": "p1", "qos_disk_id": "slow"}, {"id": "p2", "qos_disk_id": "slow"}]`
			},
			Metric: "isardvdi_isardvdi_api_qos_profile_uses",
			Expected: `
# HELP isardvdi_isardvdi_api_qos_profile_uses Places where a QoS profile is applied; 0 means defined and unused
# TYPE isardvdi_isardvdi_api_qos_profile_uses gauge
isardvdi_isardvdi_api_qos_profile_uses{kind="interface",name="limit1M",type="net"} 1
isardvdi_isardvdi_api_qos_profile_uses{kind="none",name="unlimited",type="net"} 0
isardvdi_isardvdi_api_qos_profile_uses{kind="storage_pool",name="slow",type="disk"} 2
`,
		},
		"should export only the lab options that relax a port": {
			Metric: "isardvdi_isardvdi_api_network_lab_opt",
			Expected: `
# HELP isardvdi_isardvdi_api_network_lab_opt OVS port protection relaxed by a lab option of a network interface
# TYPE isardvdi_isardvdi_api_network_lab_opt gauge
isardvdi_isardvdi_api_network_lab_opt{name="lab",type="mac_spoofing"} 1
`,
		},
		"should export the maintenance of the installation and of the categories": {
			Metric: "isardvdi_isardvdi_api_maintenance_enabled",
			Expected: `
# HELP isardvdi_isardvdi_api_maintenance_enabled Whether the whole installation is in maintenance
# TYPE isardvdi_isardvdi_api_maintenance_enabled gauge
isardvdi_isardvdi_api_maintenance_enabled 1
`,
		},
		"should count the categories in maintenance": {
			Metric: "isardvdi_isardvdi_api_maintenance_categories",
			Expected: `
# HELP isardvdi_isardvdi_api_maintenance_categories Categories in maintenance
# TYPE isardvdi_isardvdi_api_maintenance_categories gauge
isardvdi_isardvdi_api_maintenance_categories 1
`,
		},
		"should report a successful refresh": {
			Metric: "isardvdi_isardvdi_api_config_scrape_success",
			Expected: `
# HELP isardvdi_isardvdi_api_config_scrape_success Whether every setting could be read in the last refresh
# TYPE isardvdi_isardvdi_api_config_scrape_success gauge
isardvdi_isardvdi_api_config_scrape_success 1
`,
		},
		"should report a failed read and keep the other settings": {
			Routes: func(r map[string]string) {
				delete(r, "/api/v4/admin/items/table/interfaces")
			},
			Metric: "isardvdi_isardvdi_api_config_scrape_success",
			Expected: `
# HELP isardvdi_isardvdi_api_config_scrape_success Whether every setting could be read in the last refresh
# TYPE isardvdi_isardvdi_api_config_scrape_success gauge
isardvdi_isardvdi_api_config_scrape_success 0
`,
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			routes := configAPI()
			if tc.Routes != nil {
				tc.Routes(routes)
			}
			var calls atomic.Int64
			c := newConfigCollector(t, routes, &calls)

			assert.NoError(t, testutil.CollectAndCompare(c, strings.NewReader(tc.Expected), tc.Metric))
		})
	}
}

func TestIsardVDIConfigKeepsSettingsWhenAReadFails(t *testing.T) {
	t.Parallel()

	routes := configAPI()
	delete(routes, "/api/v4/admin/items/table/interfaces")
	var calls atomic.Int64
	c := newConfigCollector(t, routes, &calls)

	assert.Equal(t, 1, testutil.CollectAndCount(c, "isardvdi_isardvdi_api_maintenance_enabled"))
	assert.Equal(t, 0, testutil.CollectAndCount(c, "isardvdi_isardvdi_api_network_lab_opt"))
}

func TestIsardVDIConfigLeavesOutAnUnsetMaxTime(t *testing.T) {
	t.Parallel()

	var calls atomic.Int64
	c := newConfigCollector(t, configAPI(), &calls)

	assert.Equal(t, 0, testutil.CollectAndCount(c, "isardvdi_isardvdi_api_recycle_bin_old_entries_max_time_seconds"))
}

func TestIsardVDIConfigRefreshesEveryFiveMinutes(t *testing.T) {
	t.Parallel()

	var calls atomic.Int64
	c := newConfigCollector(t, configAPI(), &calls)
	now := time.Date(2026, 12, 10, 10, 0, 0, 0, time.UTC)
	c.now = func() time.Time { return now }

	testutil.CollectAndCount(c)
	first := calls.Load()
	require.NotZero(t, first)

	now = now.Add(configRefreshInterval - time.Second)
	testutil.CollectAndCount(c)
	assert.Equal(t, first, calls.Load())

	now = now.Add(time.Second)
	testutil.CollectAndCount(c)
	assert.Equal(t, 2*first, calls.Load())
}
