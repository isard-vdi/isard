package collector

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"sync"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/rs/zerolog"
	apiv4 "gitlab.com/isard/isardvdi/pkg/gen/oas/apiv4"
	"gitlab.com/isard/isardvdi/pkg/ogenclient"
)

const configRefreshInterval = 5 * time.Minute

var labOptFlags = []string{"mac_spoofing", "stp_bpdu", "broadcast_unlimited", "multicast_unlimited", "unicast_limit"}

// IsardVDIConfig publishes the safety and operation settings of the installation, read from apiv4.
type IsardVDIConfig struct {
	Log *zerolog.Logger
	cli apiv4.Invoker
	ctx context.Context
	now func() time.Time

	mu        sync.Mutex
	refreshed time.Time
	metrics   []prometheus.Metric
	success   float64

	descScrapeSuccess          *prometheus.Desc
	descRecycleBinCutoff       *prometheus.Desc
	descRecycleBinOldMaxTime   *prometheus.Desc
	descRecycleBinOldAction    *prometheus.Desc
	descRecycleBinDeleteAction *prometheus.Desc
	descRecycleBinItems        *prometheus.Desc
	descDefaultShutdown        *prometheus.Desc
	descShutdownRules          *prometheus.Desc
	descUnusedItemTimeoutRules *prometheus.Desc
	descUsageConsolidationJob  *prometheus.Desc
	descUsageConsolidationNext *prometheus.Desc
	descUsageDefinitions       *prometheus.Desc
	descQosProfileUses         *prometheus.Desc
	descNetworkLabOpt          *prometheus.Desc
	descMaintenanceEnabled     *prometheus.Desc
	descMaintenanceCategories  *prometheus.Desc
}

func NewIsardVDIConfig(ctx context.Context, log *zerolog.Logger, cli apiv4.Invoker) *IsardVDIConfig {
	c := &IsardVDIConfig{Log: log, cli: cli, ctx: ctx, now: time.Now}

	d := func(name, help string, labels ...string) *prometheus.Desc {
		return prometheus.NewDesc(prometheus.BuildFQName(namespace, c.String(), name), help, labels, prometheus.Labels{})
	}

	c.descScrapeSuccess = d("config_scrape_success", "Whether every setting could be read in the last refresh")
	c.descRecycleBinCutoff = d("recycle_bin_cutoff_seconds", "Time a deleted item stays recoverable in the recycle bin; 0 means it cannot be recovered")
	c.descRecycleBinOldMaxTime = d("recycle_bin_old_entries_max_time_seconds", "Age after which old recycle bin entries are processed; absent if unset")
	c.descRecycleBinOldAction = d("recycle_bin_old_entries_action", "Action configured for old recycle bin entries", "type")
	c.descRecycleBinDeleteAction = d("recycle_bin_delete_action", "Action configured when an item is deleted", "type")
	c.descRecycleBinItems = d("recycle_bin_items", "Recycle bin entries by status", "status")
	c.descDefaultShutdown = d("desktops_priority_default_shutdown_seconds", "Maximum run time of the default desktop shutdown rule; 0 means it does not shut desktops down")
	c.descShutdownRules = d("desktops_priority_shutdown_rules", "Desktop shutdown rules by range of their maximum run time", "range")
	c.descUnusedItemTimeoutRules = d("unused_item_timeout_rules", "Rules that send unused items to the recycle bin", "state")
	c.descUsageConsolidationJob = d("usage_consolidation_job", "Whether the usage consolidation job is scheduled")
	c.descUsageConsolidationNext = d("usage_consolidation_next_run_timestamp_seconds", "Next run of the usage consolidation job")
	c.descUsageDefinitions = d("usage_definitions", "Usage parameters, limits, credits and groupings defined", "type")
	c.descQosProfileUses = d("qos_profile_uses", "Places where a QoS profile is applied; 0 means defined and unused", "type", "name", "kind")
	c.descNetworkLabOpt = d("network_lab_opt", "OVS port protection relaxed by a lab option of a network interface", "name", "type")
	c.descMaintenanceEnabled = d("maintenance_enabled", "Whether the whole installation is in maintenance")
	c.descMaintenanceCategories = d("maintenance_categories", "Categories in maintenance")

	return c
}

// String shares the subsystem of IsardVDIAPI so the settings are published under the same prefix.
func (c *IsardVDIConfig) String() string {
	return "isardvdi_api"
}

func (c *IsardVDIConfig) Describe(ch chan<- *prometheus.Desc) {
	for _, d := range []*prometheus.Desc{
		c.descScrapeSuccess, c.descRecycleBinCutoff, c.descRecycleBinOldMaxTime, c.descRecycleBinOldAction,
		c.descRecycleBinDeleteAction, c.descRecycleBinItems, c.descDefaultShutdown, c.descShutdownRules,
		c.descUnusedItemTimeoutRules, c.descUsageConsolidationJob, c.descUsageConsolidationNext,
		c.descUsageDefinitions, c.descQosProfileUses, c.descNetworkLabOpt, c.descMaintenanceEnabled,
		c.descMaintenanceCategories,
	} {
		ch <- d
	}
}

func (c *IsardVDIConfig) Collect(ch chan<- prometheus.Metric) {
	c.mu.Lock()
	if c.metrics == nil || c.now().Sub(c.refreshed) >= configRefreshInterval {
		c.metrics, c.success = c.read()
		c.refreshed = c.now()
	}
	metrics, success := c.metrics, c.success
	c.mu.Unlock()

	for _, m := range metrics {
		ch <- m
	}
	ch <- prometheus.MustNewConstMetric(c.descScrapeSuccess, prometheus.GaugeValue, success)
}

type configReader struct {
	c       *IsardVDIConfig
	mu      sync.Mutex
	metrics []prometheus.Metric
	failed  bool
}

func (r *configReader) gauge(desc *prometheus.Desc, v float64, labels ...string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.metrics = append(r.metrics, prometheus.MustNewConstMetric(desc, prometheus.GaugeValue, v, labels...))
}

func (r *configReader) fail(what string, err error) {
	r.c.Log.Error().Str("collector", r.c.String()).Err(err).Msg(what)
	r.mu.Lock()
	r.failed = true
	r.mu.Unlock()
}

// decode turns a typed apiv4 response into a plain value, so the reader does not depend on the generated field names.
func decode[T any](res any, out *T) error {
	m, ok := res.(json.Marshaler)
	if !ok {
		return fmt.Errorf("unexpected response %T", res)
	}
	b, err := m.MarshalJSON()
	if err != nil {
		return err
	}
	return json.Unmarshal(b, out)
}

func (c *IsardVDIConfig) read() ([]prometheus.Metric, float64) {
	r := &configReader{c: c}
	var wg sync.WaitGroup

	wg.Go(func() { c.readRecycleBin(r) })
	wg.Go(func() { c.readShutdownRules(r) })
	wg.Go(func() { c.readUnusedItemTimeoutRules(r) })
	wg.Go(func() { c.readUsage(r) })
	wg.Go(func() { c.readQosAndNetworks(r) })
	wg.Go(func() { c.readMaintenance(r) })
	wg.Wait()

	if r.failed {
		return r.metrics, 0
	}
	return r.metrics, 1
}

func (c *IsardVDIConfig) readRecycleBin(r *configReader) {
	if res, err := c.cli.GetSystemCutoffTime(c.ctx); err != nil {
		r.fail("get recycle bin cutoff time", err)
	} else if v, ok := res.(*apiv4.RecycleBinSystemCutoffTimeResponse); !ok {
		r.fail("get recycle bin cutoff time", ogenclient.AsAPIError(res))
	} else {
		var body struct {
			Cutoff any `json:"recycle_bin_cuttoff_time"`
		}
		if err := decode(v, &body); err != nil {
			r.fail("decode recycle bin cutoff time", err)
		} else if hours, ok := body.Cutoff.(float64); ok {
			r.gauge(c.descRecycleBinCutoff, hours*3600)
		} else {
			r.gauge(c.descRecycleBinCutoff, 0)
		}
	}

	if res, err := c.cli.GetOldEntriesConfig(c.ctx); err != nil {
		r.fail("get recycle bin old entries config", err)
	} else if v, ok := res.(*apiv4.RecycleBinOldEntriesConfig); !ok {
		r.fail("get recycle bin old entries config", ogenclient.AsAPIError(res))
	} else {
		var body struct {
			MaxTime *float64 `json:"max_time"`
			Action  *string  `json:"action"`
		}
		if err := decode(v, &body); err != nil {
			r.fail("decode recycle bin old entries config", err)
		} else {
			if body.MaxTime != nil {
				r.gauge(c.descRecycleBinOldMaxTime, *body.MaxTime*3600)
			}
			action := "none"
			if body.Action != nil && *body.Action != "" {
				action = *body.Action
			}
			r.gauge(c.descRecycleBinOldAction, 1, action)
		}
	}

	if res, err := c.cli.GetDeleteAction(c.ctx); err != nil {
		r.fail("get recycle bin delete action", err)
	} else {
		var action string
		if err := decode(res, &action); err != nil {
			r.fail("decode recycle bin delete action", fmt.Errorf("%w: %w", err, ogenclient.AsAPIError(res)))
		} else {
			r.gauge(c.descRecycleBinDeleteAction, 1, action)
		}
	}

	if res, err := c.cli.GetRecycleBinStatus(c.ctx); err != nil {
		r.fail("get recycle bin status", err)
	} else if v, ok := res.(*apiv4.RecycleBinStatusResponse); !ok {
		r.fail("get recycle bin status", ogenclient.AsAPIError(res))
	} else {
		var body struct {
			ByStatus map[string]float64 `json:"by_status"`
		}
		if err := decode(v, &body); err != nil {
			r.fail("decode recycle bin status", err)
		} else {
			for status, n := range body.ByStatus {
				r.gauge(c.descRecycleBinItems, n, status)
			}
		}
	}
}

func (c *IsardVDIConfig) table(name string) ([]map[string]any, error) {
	res, err := c.cli.AdminTableGet(c.ctx, apiv4.AdminTableGetParams{Table: name})
	if err != nil {
		return nil, err
	}
	v, ok := res.(*apiv4.AdminTableGetOK)
	if !ok {
		return nil, ogenclient.AsAPIError(res)
	}
	var rows []map[string]any
	if err := decode(v, &rows); err != nil {
		return nil, fmt.Errorf("table %s: %w", name, err)
	}
	return rows, nil
}

func shutdownRange(minutes float64) string {
	switch {
	case minutes < 60:
		return "<1h"
	case minutes < 4*60:
		return "1-4h"
	case minutes <= 24*60:
		return "4-24h"
	default:
		return ">24h"
	}
}

// shutdownMax returns the maximum minutes of a rule, or false when the rule does not shut desktops down.
func shutdownMax(rule map[string]any) (float64, bool) {
	if op, _ := rule["op"].(string); op != "" && op != "shutdown" {
		return 0, false
	}
	s, ok := rule["shutdown"].(map[string]any)
	if !ok {
		return 0, false
	}
	m, ok := s["max"].(float64)
	return m, ok && m > 0
}

func (c *IsardVDIConfig) readShutdownRules(r *configReader) {
	rows, err := c.table("desktops_priority")
	if err != nil {
		r.fail("list desktop shutdown rules", err)
		return
	}
	ranges := map[string]float64{"<1h": 0, "1-4h": 0, "4-24h": 0, ">24h": 0}
	defaultSeconds := 0.0
	for _, rule := range rows {
		max, ok := shutdownMax(rule)
		if !ok {
			continue
		}
		ranges[shutdownRange(max)]++
		if name, _ := rule["name"].(string); name == "default" {
			defaultSeconds = max * 60
		}
	}
	r.gauge(c.descDefaultShutdown, defaultSeconds)
	for name, n := range ranges {
		r.gauge(c.descShutdownRules, n, name)
	}
}

func (c *IsardVDIConfig) readUnusedItemTimeoutRules(r *configReader) {
	rows, err := c.table("unused_item_timeout")
	if err != nil {
		r.fail("list unused item timeout rules", err)
		return
	}
	states := map[string]float64{"enabled": 0, "disabled": 0}
	for _, rule := range rows {
		if cutoff, ok := rule["cutoff_time"].(float64); ok && cutoff > 0 {
			states["enabled"]++
		} else {
			states["disabled"]++
		}
	}
	for state, n := range states {
		r.gauge(c.descUnusedItemTimeoutRules, n, state)
	}
}

func (c *IsardVDIConfig) readUsage(r *configReader) {
	if res, err := c.cli.AdminSchedulerJobsSystem(c.ctx); err != nil {
		r.fail("list scheduler system jobs", err)
	} else {
		var jobs []struct {
			Name        string   `json:"name"`
			NextRunTime *float64 `json:"next_run_time"`
		}
		if err := decode(res, &jobs); err != nil {
			r.fail("decode scheduler system jobs", fmt.Errorf("%w: %w", err, ogenclient.AsAPIError(res)))
		} else {
			scheduled := 0.0
			for _, j := range jobs {
				if j.Name != "consolidate consumptions" {
					continue
				}
				scheduled = 1
				if j.NextRunTime != nil {
					r.gauge(c.descUsageConsolidationNext, *j.NextRunTime)
				}
				break
			}
			r.gauge(c.descUsageConsolidationJob, scheduled)
		}
	}

	for typ, table := range map[string]string{
		"parameter": "usage_parameter",
		"limit":     "usage_limit",
		"credit":    "usage_credit",
		"grouping":  "usage_grouping",
	} {
		rows, err := c.table(table)
		if err != nil {
			r.fail("list usage "+typ+"s", err)
			continue
		}
		r.gauge(c.descUsageDefinitions, float64(len(rows)), typ)
	}
}

func (c *IsardVDIConfig) readQosAndNetworks(r *configReader) {
	uses := map[[3]string]float64{}
	profiles := func(typ, table string) bool {
		rows, err := c.table(table)
		if err != nil {
			r.fail("list "+table+" profiles", err)
			return false
		}
		for _, p := range rows {
			if id, _ := p["id"].(string); id != "" {
				uses[[3]string{typ, id, "none"}] = 0
			}
		}
		return true
	}
	netOK := profiles("net", "qos_net")
	diskOK := profiles("disk", "qos_disk")

	interfaces, err := c.table("interfaces")
	if err != nil {
		r.fail("list network interfaces", err)
	} else {
		for _, iface := range interfaces {
			id, _ := iface["id"].(string)
			if qos, _ := iface["qos_id"].(string); qos != "" && netOK {
				uses[[3]string{"net", qos, "interface"}]++
			}
			opts, _ := iface["lab_opts"].(map[string]any)
			for _, flag := range labOptFlags {
				if on, _ := opts[flag].(bool); on {
					r.gauge(c.descNetworkLabOpt, 1, id, flag)
				}
			}
		}
	}

	pools, err := c.table("storage_pool")
	if err != nil {
		r.fail("list storage pools", err)
	} else if diskOK {
		for _, pool := range pools {
			if qos, _ := pool["qos_disk_id"].(string); qos != "" {
				uses[[3]string{"disk", qos, "storage_pool"}]++
			}
		}
	}

	used := map[[2]string]bool{}
	for k, n := range uses {
		if k[2] != "none" && n > 0 {
			used[[2]string{k[0], k[1]}] = true
		}
	}
	keys := make([][3]string, 0, len(uses))
	for k := range uses {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(i, j int) bool { return fmt.Sprint(keys[i]) < fmt.Sprint(keys[j]) })
	for _, k := range keys {
		if k[2] == "none" && used[[2]string{k[0], k[1]}] {
			continue
		}
		r.gauge(c.descQosProfileUses, uses[k], k[0], k[1], k[2])
	}
}

func (c *IsardVDIConfig) readMaintenance(r *configReader) {
	if res, err := c.cli.MaintenanceStatus(c.ctx); err != nil {
		r.fail("get maintenance status", err)
	} else if v, ok := res.(*apiv4.MaintenanceStatusResponse); !ok {
		r.fail("get maintenance status", ogenclient.AsAPIError(res))
	} else {
		enabled := 0.0
		if v.Enabled.Or(false) {
			enabled = 1
		}
		r.gauge(c.descMaintenanceEnabled, enabled)
	}

	rows, err := c.table("categories")
	if err != nil {
		r.fail("list categories", err)
		return
	}
	n := 0.0
	for _, cat := range rows {
		if on, _ := cat["maintenance"].(bool); on {
			n++
		}
	}
	r.gauge(c.descMaintenanceCategories, n)
}
