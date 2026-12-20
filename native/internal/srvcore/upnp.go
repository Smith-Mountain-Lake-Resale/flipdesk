package srvcore

import (
	"context"
	"fmt"
	"net"
	"strings"
	"sync"
	"time"

	"github.com/huin/goupnp"
	"github.com/huin/goupnp/dcps/internetgateway2"
)

// gateway is the subset of the IGD WAN*Connection services we use. All of
// WANIPConnection1/2 and WANPPPConnection1 satisfy it.
type gateway interface {
	AddPortMappingCtx(ctx context.Context, remoteHost string, extPort uint16, proto string, intPort uint16,
		intClient string, enabled bool, desc string, lease uint32) error
	DeletePortMappingCtx(ctx context.Context, remoteHost string, extPort uint16, proto string) error
	GetExternalIPAddressCtx(ctx context.Context) (string, error)
	GetServiceClient() *goupnp.ServiceClient
}

type Mapping struct {
	External int    `json:"external"`
	Internal int    `json:"internal"`
	Purpose  string `json:"purpose"`
	OK       bool   `json:"ok"`
	Error    string `json:"error,omitempty"`
}

type UPnPStatus struct {
	State      string    `json:"state"` // off | searching | mapped | partial | not_found | error
	Gateway    string    `json:"gateway,omitempty"`
	LocalIP    string    `json:"local_ip,omitempty"`
	ExternalIP string    `json:"external_ip,omitempty"`
	CGNAT      bool      `json:"cgnat,omitempty"`
	Mappings   []Mapping `json:"mappings,omitempty"`
	Error      string    `json:"error,omitempty"`
	Checked    time.Time `json:"checked"`
}

// UPnP keeps router port forwards alive while the server runs.
type UPnP struct {
	Want []Mapping // External/Internal/Purpose
	Log  func(string)

	mu     sync.Mutex
	st     UPnPStatus
	gw     gateway
	mapped []Mapping
}

func (u *UPnP) Status() UPnPStatus {
	u.mu.Lock()
	defer u.mu.Unlock()
	return u.st
}

func (u *UPnP) setStatus(f func(*UPnPStatus)) {
	u.mu.Lock()
	defer u.mu.Unlock()
	f(&u.st)
	u.st.Checked = time.Now()
}

func discover(ctx context.Context) (gateway, error) {
	ctx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	var errs []string
	if cs, _, err := internetgateway2.NewWANIPConnection2ClientsCtx(ctx); err == nil && len(cs) > 0 {
		return cs[0], nil
	} else if err != nil {
		errs = append(errs, err.Error())
	}
	if cs, _, err := internetgateway2.NewWANIPConnection1ClientsCtx(ctx); err == nil && len(cs) > 0 {
		return cs[0], nil
	} else if err != nil {
		errs = append(errs, err.Error())
	}
	if cs, _, err := internetgateway2.NewWANPPPConnection1ClientsCtx(ctx); err == nil && len(cs) > 0 {
		return cs[0], nil
	} else if err != nil {
		errs = append(errs, err.Error())
	}
	if len(errs) > 0 {
		return nil, fmt.Errorf("UPnP discovery failed: %s", strings.Join(errs, "; "))
	}
	return nil, nil
}

// CGNAT reports whether the router's "public" address is itself private or
// carrier-grade NAT (100.64.0.0/10) - then forwarding can't make you reachable.
func CGNAT(ip net.IP) bool {
	if ip == nil {
		return false
	}
	_, cg, _ := net.ParseCIDR("100.64.0.0/10")
	return ip.IsPrivate() || cg.Contains(ip)
}

func (u *UPnP) log(s string) {
	if u.Log != nil {
		u.Log(s)
	}
}

// Run maps the ports, renews them every 20 minutes and removes them on exit.
func (u *UPnP) Run(ctx context.Context) {
	defer u.unmapAll()
	for {
		u.refresh(ctx)
		select {
		case <-ctx.Done():
			return
		case <-time.After(20 * time.Minute):
		}
	}
}

func (u *UPnP) refresh(ctx context.Context) {
	if u.gw == nil {
		u.setStatus(func(s *UPnPStatus) { s.State = "searching"; s.Error = "" })
		gw, err := discover(ctx)
		if err != nil || gw == nil {
			msg := "No UPnP router found. Turn on UPnP in your router's settings, or forward the ports by hand."
			if err != nil {
				msg += " (" + err.Error() + ")"
			}
			u.setStatus(func(s *UPnPStatus) { s.State, s.Error = "not_found", msg })
			u.log("[upnp] " + msg)
			return
		}
		u.gw = gw
	}
	sc := u.gw.GetServiceClient()
	local := sc.LocalAddr()
	gwName := ""
	if sc.RootDevice != nil {
		gwName = strings.TrimSpace(sc.RootDevice.Device.FriendlyName + " " + sc.RootDevice.Device.ModelName)
	}
	cctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	ext, extErr := u.gw.GetExternalIPAddressCtx(cctx)
	var results []Mapping
	ok := 0
	for _, m := range u.Want {
		r := m
		err := u.gw.AddPortMappingCtx(cctx, "", uint16(m.External), "TCP", uint16(m.Internal), local.String(), true,
			"FlipDesk "+m.Purpose, 3600)
		if err != nil && (strings.Contains(err.Error(), "725") || strings.Contains(strings.ToLower(err.Error()), "onlypermanentleases")) {
			err = u.gw.AddPortMappingCtx(cctx, "", uint16(m.External), "TCP", uint16(m.Internal), local.String(), true,
				"FlipDesk "+m.Purpose, 0) // router only supports permanent leases
		}
		if err != nil {
			r.Error = friendlyUPnP(err, m.External)
		} else {
			r.OK = true
			ok++
		}
		results = append(results, r)
	}
	u.mu.Lock()
	u.mapped = nil
	for _, r := range results {
		if r.OK {
			u.mapped = append(u.mapped, r)
		}
	}
	u.mu.Unlock()
	state := "mapped"
	if ok == 0 {
		state = "error"
	} else if ok < len(results) {
		state = "partial"
	}
	u.setStatus(func(s *UPnPStatus) {
		s.State, s.Gateway, s.LocalIP, s.Mappings, s.Error = state, gwName, local.String(), results, ""
		if extErr == nil {
			s.ExternalIP = ext
			s.CGNAT = CGNAT(net.ParseIP(ext))
		}
		if ok == 0 && len(results) > 0 {
			s.Error = results[0].Error
		}
	})
	u.log(fmt.Sprintf("[upnp] %s via %s: %d/%d port(s) forwarded to %s, external IP %s", state, gwName, ok, len(results), local, ext))
	if extErr != nil { // the gateway may have gone; rediscover next time
		u.gw = nil
	}
}

func friendlyUPnP(err error, port int) string {
	s := err.Error()
	switch {
	case strings.Contains(s, "718"):
		return fmt.Sprintf("Port %d is already forwarded to another device on your network.", port)
	case strings.Contains(s, "606") || strings.Contains(s, "Action not authorized"):
		return "Your router refused the request. Allow UPnP changes in the router's settings."
	}
	return s
}

func (u *UPnP) unmapAll() {
	u.mu.Lock()
	gw, maps := u.gw, u.mapped
	u.mapped = nil
	u.mu.Unlock()
	if gw == nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	for _, m := range maps {
		_ = gw.DeletePortMappingCtx(ctx, "", uint16(m.External), "TCP")
	}
	u.setStatus(func(s *UPnPStatus) { s.State, s.Mappings = "off", nil })
}
