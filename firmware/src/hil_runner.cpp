/*
 * hil_runner -- serial-command-driven ESP32-BLE-Gamepad firmware for the
 * hardware-in-the-loop test harness.
 *
 * The host (the Raspberry Pi tester) drives this over USB serial, one command
 * per line, and watches the resulting BLE HID events on /dev/input/eventN.
 * Unlike the TestAll example this does nothing on its own: it waits for BEGIN,
 * then applies exactly the input the host asks for, with autoReport off and an
 * explicit sendReport() per command so every host-side event batch is
 * attributable to one command.
 *
 * Protocol: 115200 8N1, '\n'-terminated ASCII. Every command produces exactly
 * one reply line: OK, ERR <reason>, or a value line (PONG / CONN 0|1 / DIS ...
 * / PNP ... / RSIZE ... / PEER ... / BURST ... / T ... / STATS ...). See
 * docs/serial-protocol.md.
 *
 * Requires ESP32-BLE-Gamepad with getHidReportSize() /
 * getHidReportDescriptorSize() (used by RSIZE?).
 */

#include <Arduino.h>
#include <climits>
#include <BleGamepad.h>
#include <NimBLEDevice.h>
#include <Preferences.h>
#include <esp_mac.h>
#include <new>
#include <soc/soc_caps.h>
// The console is the chip's own USB Serial/JTAG port (desktop builds, builder/build.sh --desktop), not UART0.
#if SOC_USB_SERIAL_JTAG_SUPPORTED && ARDUINO_USB_MODE && ARDUINO_USB_CDC_ON_BOOT
#define HIL_USB_CONSOLE 1
#include <hal/usb_serial_jtag_ll.h>
#endif
#include "hil_profile.h"
#include "hil_slots.h"
#include "hil_stats.h"

// HIL_DEVICE_NAME (hil_profile.h): "HILpad <board>" for CI/release, "HILdev
// <board>" for the `local` profile, or a -D override; a desktop build adds the
// end of its address (builtInName(), below). Keep it <= 18 chars --
// it has to fit the 31-byte legacy BLE advertising packet alongside flags +
// appearance + the HID service UUID or NimBLE drops the UUID then the name.
// hil_runner reports the live value over serial via `NAME?`.
//
// A name stored with `NAME <text>` (NVS, below) replaces it, so two boards of one kind on one site don't advertise the
// same name. BleGamepad takes its name only in its constructor and NVS can't be read during static initialization, so
// the object is built in setup() (placement new into this storage), once the stored name is known; nothing touches
// bleGamepad before that.
alignas(BleGamepad) static unsigned char bleGamepadStorage[sizeof(BleGamepad)];
static BleGamepad &bleGamepad = *reinterpret_cast<BleGamepad *>(bleGamepadStorage);

// begin() returns at once and brings Bluetooth up in the library's own task. Until then most commands use NimBLE or
// library objects that don't exist yet: SETTINGS?, BONDS? and ADDR? in the first ~0.2 s crashed the board ("assert
// failed: npl_freertos_mutex_pend"). onStarted() runs in that task once they all exist; loop() reads no command
// before it. After BLE_START_WAIT_MS without it, handle() takes the commands that need no Bluetooth.
static volatile bool bleStarted = false;
static const uint32_t BLE_START_WAIT_MS = 5000;
class HilGamepad : public BleGamepad
{
public:
    using BleGamepad::BleGamepad;
    void onStarted(NimBLEServer *) override { bleStarted = true; }
};
static_assert(sizeof(HilGamepad) == sizeof(BleGamepad), "bleGamepadStorage is sized for BleGamepad");
static BleGamepadConfiguration bleGamepadConfig;

// --- board identity (NVS namespace "hil"): a stored BLE name and a host accept list ---------------------------------
// NAME <text> | NAME -   store (or clear) the advertised name, then restart to apply it -- BleGamepad sets it once.
// ALLOW <addr>[,<addr>...] | ALLOW -   only these hosts may connect (or any host): NimBLE's filter accept list and an
//                          advertising connect filter, applied at once, no restart. A host's name isn't visible at
//                          connect time, only its address, so this is by address.
// BAN CURRENT | BAN <addr> | UNBAN <addr> | BAN -   keep a host off: the connected one (by its identity address, so a
//                          host with changing private addresses is caught once it has paired), or an address; BAN -
//                          clears them all. A banned host is disconnected as soon as it's seen and its bond dropped.
//                          The accept list can only allow, so this is enforced here, from loop().
// BAN?                    -> BAN <addr,...|->
// IDENT?                  -> IDENT stored=<0|1> allow=<addr,...|-> ban=<addr,...|->
// SETTINGS?               -> every setting in one line (below); FACTORYRESET wipes NVS and restarts on the defaults
// The harness sets both for the host under test (host/hil/identity.py); a flash that wipes NVS clears both.
static const size_t HIL_NAME_MAX = 18;  // the legacy advertising packet's room, see above
static const int HIL_ALLOW_MAX = 4;
static String storedName;  // "" = builtInName()
static String allowList;   // "" = any host
static String banList;     // "" = nobody banned
static std::string padName;
static bool allowPending = false;  // allowList changed (or set at boot) and not yet in NimBLE
static String allowLoaded;         // the list NimBLE has (its accept list and connect filter): none at boot
// allowLoaded after a load NimBLE refused part of: no ALLOW list equals it, so the next ALLOW loads again.
static const char *const ALLOW_PARTIAL = "?";
static bool advHeld = false;  // allowApply() stopped advertising for a pending list while a host is connected

// The name with none stored: HIL_DEVICE_NAME. A desktop build (HIL_NAME_ADDR, builder/build.sh --desktop) adds the last
// four digits of the board's BLE address, "HILdev c3-077A", so two boards of one kind differ without being named.
// Read from the efuses, as BleGamepad takes the name before NimBLE is up: the same address ADDR? gives.
static std::string builtInName()
{
#ifdef HIL_NAME_ADDR
    static_assert(sizeof(HIL_DEVICE_NAME) - 1 + 5 <= HIL_NAME_MAX, "HIL_DEVICE_NAME is too long for HIL_NAME_ADDR");
    uint8_t mac[6];
    char end[6];
    if (esp_read_mac(mac, ESP_MAC_BT) != ESP_OK) return HIL_DEVICE_NAME;
    snprintf(end, sizeof end, "-%02X%02X", mac[4], mac[5]);
    return std::string(HIL_DEVICE_NAME) + end;
#else
    return HIL_DEVICE_NAME;
#endif
}

static void identityLoad()
{
    Preferences p;
    if (!p.begin("hil", false)) return;  // read-write: a read-only open of a missing namespace logs an error
    storedName = p.getString("name", "");
    allowList = p.getString("allow", "");
    banList = p.getString("ban", "");
    p.end();
}

static bool identityStore(const char *key, const String &value)
{
    Preferences p;
    if (!p.begin("hil", false)) return false;
    bool ok = value.length() ? p.putString(key, value) == value.length() : p.remove(key) || !p.isKey(key);
    p.end();
    return ok;
}

// "AA:BB:CC:DD:EE:FF"
static bool validAddr(const String &a)
{
    if (a.length() != 17) return false;
    for (int i = 0; i < 17; i++)
    {
        char ch = a[i];
        if (i % 3 == 2 ? ch != ':' : !isxdigit((unsigned char)ch)) return false;
    }
    return true;
}

// Is addr one of the comma-separated addresses in list?
static bool inList(const String &list, const String &addr)
{
    if (!list.length() || !addr.length()) return false;
    return ("," + list + ",").indexOf("," + addr + ",") >= 0;
}

static String upperAddr(const NimBLEAddress &a)
{
    String s(a.toString().c_str());
    s.toUpperCase();
    return s;
}

// The links NimBLE's host has, by handle: the server's peers and the board's own link table (onLinkEvent()), each
// confirmed with ble_gap_conn_find, no handle twice. Fills out (up to max) and returns how many. Defined with STATS?.
static const int HIL_LINK_SLOTS = 8;  // more than CONFIG_BT_NIMBLE_MAX_CONNECTIONS on any board
static int liveLinks(uint16_t *out, int max);

// Checked from loop() every 50 ms, by the connection address and by the identity address (a host with private
// addresses, once it has paired and been resolved):
// - a banned host connected: disconnect it and drop its bond;
// - an accept list is set and the connected host isn't on it (it connected before ALLOW): disconnect it. Its bond
//   stays; the accept list keeps it out from now on.
// Bans are checked on every live link, paired or not: a banned host that never pairs would otherwise keep a link
// slot while no other host is connected. The accept list waits for a paired link (bleGamepad.isConnected()), as
// before: a host with private addresses isn't resolved to its identity until it pairs, and the advertising connect
// filter already keeps other hosts out.
static void banCheck()
{
    static uint32_t last = 0;
    if ((!banList.length() && !allowList.length()) || millis() - last < 50) return;
    last = millis();
    if (!NimBLEDevice::isInitialized()) return;
    NimBLEServer *server = NimBLEDevice::getServer();
    if (!server) return;
    bool paired = bleGamepad.isConnected();
    // Every live link, not just the server's peer list: a host that connects while that list is full of stale
    // entries isn't recorded there, and would otherwise stay connected banned.
    uint16_t handles[HIL_LINK_SLOTS + CONFIG_BT_NIMBLE_MAX_CONNECTIONS];
    int count = liveLinks(handles, sizeof handles / sizeof handles[0]);
    for (int i = 0; i < count; i++)
    {
        uint16_t handle = handles[i];
        NimBLEConnInfo ci = server->getPeerInfoByHandle(handle);
        String a = upperAddr(ci.getAddress()), id = upperAddr(ci.getIdAddress());
        if (inList(banList, a) || inList(banList, id))
        {
            NimBLEDevice::deleteBond(ci.getIdAddress());
            server->disconnect(handle);
        }
        else if (paired && allowList.length() && !inList(allowList, a) && !inList(allowList, id))
            server->disconnect(handle);
    }
}

// Loads allowList into NimBLE once BLE is up (begin()'s server task brings it up and starts advertising some time
// after setup()). The accept list can't change while advertising, so advertising stops for it and restarts. Only
// while no host is connected: applied with a connection up (the library keeps advertising then, for more hosts),
// the new list didn't take -- a host left off it got back in after a disconnect (Pi 4, 2026-12-04). So with a host
// connected this only stops advertising and leaves the change pending; banCheck() disconnects a host the new list
// leaves out, and once nothing is connected and NimBLE advertises again, the list is applied here. Each address
// goes in as public and as random: most hosts connect with their public address, some controllers only have a
// random static one.
// Loads allowList into NimBLE (accept list and connect filter) and advertises with it. Advertising is stopped for
// it, since the list can't change while advertising. Returns whether advertising started.
static bool allowLoad(NimBLEAdvertising *adv)
{
    adv->stop();
    // Fail closed on an old address that won't come out: advertising with it still listed would let that host in.
    // The change stays pending with advertising off, and advRescue() tries the load again 2 s later.
    for (size_t n = NimBLEDevice::getWhiteListCount(); n > 0; n--)
        if (!NimBLEDevice::whiteListRemove(NimBLEDevice::getWhiteListAddress(0))) return false;
    bool whole = true;  // every new address in
    int from = 0;
    while (from < (int)allowList.length())
    {
        int comma = allowList.indexOf(',', from);
        String a = allowList.substring(from, comma < 0 ? allowList.length() : comma);
        from = comma < 0 ? allowList.length() : comma + 1;
        if (!validAddr(a)) continue;
        std::string sa(a.c_str());
        whole &= NimBLEDevice::whiteListAdd(NimBLEAddress(sa, BLE_ADDR_PUBLIC));
        whole &= NimBLEDevice::whiteListAdd(NimBLEAddress(sa, BLE_ADDR_RANDOM));
    }
    // Fail closed: with addresses listed but none taken by the controller (its list full or refusing), the connect
    // filter stays on with an empty list -- nobody connects -- rather than off, which would let any host in.
    // IDENT? still shows the stored list.
    adv->setScanFilter(false, allowList.length() > 0);
    allowLoaded = whole ? allowList : String(ALLOW_PARTIAL);
    allowPending = false;
    advHeld = false;
    return adv->start();
}

static void allowApply()
{
    if (!allowPending || !NimBLEDevice::isInitialized()) return;
    NimBLEAdvertising *adv = NimBLEDevice::getAdvertising();
    if (bleGamepad.isConnected())
    {
        if (adv->isAdvertising()) adv->stop();  // no new host under the old list meanwhile
        advHeld = true;
        return;  // still pending: applied once nothing is connected
    }
    if (!adv->isAdvertising()) return;  // the library hasn't (re)started advertising yet (advRescue() covers never)
    allowLoad(adv);
}

// Advertising restarts advRescue() made since boot: STATS? adv_rescue=.
static uint32_t advRescues = 0;


// The board advertises whenever it has room for another host (the library keeps advertising with one connected, for
// more), but nothing restarts advertising that stopped by itself: NimBLE starts it on a disconnect, the library on a
// connect, allowApply() after a list change, each once. When that one start is missed or undone, the board stays
// dark until it resets: a bonded host can't reconnect and a GATT scan finds nothing. Seen on the Mac's C3 after the
// soak's kept-bond reconnect (an ALLOW that drops the host, then the old list again): 2026-12-24 and 12-26, and 1 in
// 3 such reconnects in a loop -- disconnected, list applied, not advertising, until a reset. So after 2 s off when
// it should be on, this loads a pending list (allowApply() waits for advertising first) or starts advertising
// again. Armed only once advertising has been seen since boot: begin()'s server task starts it the first time.
// Room is counted from the links NimBLE's host still has (liveLinks()), not the server's peer list: an entry whose
// link has gone (stale, STATS? peers= above live=) would otherwise count against CONFIG_BT_NIMBLE_MAX_CONNECTIONS and
// keep the board dark. Suspected on the Mac's S3 (2026-12-26): linked to the Mac and dark, adv_rescue=0, after 67
// connections from a banned host that the board kept dropping.
static void advRescue()
{
    static bool armed = false;
    static uint32_t offSince = 0;
    if (!NimBLEDevice::isInitialized()) return;
    NimBLEServer *server = NimBLEDevice::getServer();
    NimBLEAdvertising *adv = NimBLEDevice::getAdvertising();
    bool on = adv->isAdvertising();
    armed = armed || on;
    bool want = server && liveLinks(nullptr, 0) < CONFIG_BT_NIMBLE_MAX_CONNECTIONS &&
                !(allowPending && bleGamepad.isConnected());  // allowApply() holds it off then, on purpose
    if (!armed || on || !want)
    {
        offSince = 0;
        return;
    }
    uint32_t now = millis();
    if (!offSince)
    {
        offSince = now ? now : 1;
        return;
    }
    if (now - offSince < 2000) return;
    offSince = 0;  // a start that fails is tried again 2 s later, and counted only once one works
    if (allowPending ? allowLoad(adv) : adv->start()) advRescues++;
}

// Advertising-data refreshes advRefresh() sent since boot, and the ones the stack refused: STATS? adv_refresh=,
// adv_refresh_err=.
static uint32_t advRefreshes = 0;
static uint32_t advRefreshErrs = 0;
static const uint32_t HIL_ADV_REFRESH_MS = 5000;

// NimBLE sends the advertising data (name, appearance, HID service) to the controller once, then starts advertising
// with whatever the controller holds: a restart never sends it again. Seen on the Mac's S3 (2026-12-27), linked to
// the Mac after ~50 connections from a banned host: advertising (adv=1, and a scan sees it come and go with a
// stop/start) but with an empty payload, so no scan by name or HID service finds the board, while NimBLE's copy of
// the data is intact. The cause is below NimBLE (a host reset sends the data again: onHostSync()). So while
// advertising this sends NimBLE's copy again every HIL_ADV_REFRESH_MS: a payload the controller lost comes back
// within that.
static void advRefresh()
{
    static uint32_t last = 0;
    if (!NimBLEDevice::isInitialized()) return;
    NimBLEAdvertising *adv = NimBLEDevice::getAdvertising();
    uint32_t now = millis();
    if (now - last < HIL_ADV_REFRESH_MS) return;
    last = now;
    if (!adv->isAdvertising()) return;
    if (adv->refreshAdvertisingData()) advRefreshes++;
    else advRefreshErrs++;
}

// Upper bound on BURST iterations -- a tight sendReport() loop past this risks
// overrunning the NimBLE notification queue / tripping the task watchdog.
static const int HIL_BURST_MAX = 2000;

static String line;

// Defined with the LED code below; reply() calls it so every ERR reply flashes red on an RGB status LED.
static void ledError();

static void reply(const char *s)
{
    Serial.println(s);
    if (s[0] == 'E' && s[1] == 'R' && s[2] == 'R') ledError();
}

// The library's SInput heartbeat period as last set by HEARTBEAT; RESET puts back the default.
#if HIL_SINPUT && defined(BLE_GAMEPAD_HAS_SINPUT_HEARTBEAT)
static uint32_t heartbeatMs = BLE_GAMEPAD_SINPUT_HEARTBEAT_MS;
#endif

// Input reports sent since boot -- STATS? reports it as a "how busy was BLE" counter. Every sendReport() goes
// through here.
static uint32_t reportsSent = 0;
static void sendRpt()
{
    bleGamepad.sendReport();
    reportsSent++;
}

// MCU health: STATS?, TASKS? and TEMP? (firmware/include/hil_stats.h, shared with the Bluepad32 observer).
// The Bluetooth stack's tasks, summed into bt=: NimBLE's host and the controller.
static const char *const HIL_BT_TASKS[] = {"nimble_host", "btController", nullptr};
static hil_stats_state_t statsState;
static hil_task_window_t tasksWindow;

// The host's signal as this board receives it, in dBm, from the controller's last packets on the link (HCI Read
// RSSI): the first connected peer's, or INT_MIN when there is no connection or the read fails. One host per board
// on the rig, so "first" is the host. A link-quality trend for the report -- a board at -85 dBm fails reconnects
// that one at -50 dBm doesn't.
static int linkRssi()
{
    NimBLEServer *server = NimBLEDevice::getServer();
    if (!server) return INT_MIN;
    for (uint16_t handle : server->getPeerDevices())
    {
        int8_t rssi = 0;
        // 127 is the spec's "not available"
        if (ble_gap_conn_rssi(handle, &rssi) == 0 && rssi != 127) return rssi;
    }
    return INT_MIN;
}

// The live link's connection handle, or BLE_HS_CONN_HANDLE_NONE: the first connected peer, as linkRssi() (one host
// per board), found by handle (ble_gap_conn_find). PEERINFO?, SEC? and BAN CURRENT read the link through it, not
// through getPeerInfo(), whose slot bug in NimBLE-Arduino 2.5.2-2.6.1 reads all zeros whenever the live link isn't in
// slot 0 (docs/TODO.md "NimBLE-Arduino").
static uint16_t liveLinkHandle()
{
    NimBLEServer *server = NimBLEDevice::getServer();
    if (!server || !bleGamepad.isConnected()) return BLE_HS_CONN_HANDLE_NONE;
    struct ble_gap_conn_desc desc;
    for (uint16_t handle : server->getPeerDevices())
        if (ble_gap_conn_find(handle, &desc) == 0) return handle;
    return BLE_HS_CONN_HANDLE_NONE;
}

// The links as this board sees them, for STATS?: connections since boot, how long the oldest live one has been up,
// and why the last one ended. From NimBLE's GAP event listener, which sees every connect and disconnect without
// taking the library's server callbacks. Each live link is kept by handle, so a second host that comes and goes
// (a banned one the board drops) leaves the first host's link_ms alone. The listener runs on the NimBLE host task and
// STATS? on the loop task: the 32-bit values are read and written whole; the link table goes through linkMux.
static struct ble_gap_event_listener linkListener;
static bool linkListening = false;
static volatile uint32_t linkCount = 0;  // connections established since boot
struct HilLink
{
    uint16_t handle;  // BLE_HS_CONN_HANDLE_NONE: free
    int64_t sinceUs;  // esp_timer when it came up (64-bit: no wrap)
};
static HilLink links[HIL_LINK_SLOTS] = {};
static bool linksInit = false;
static portMUX_TYPE linkMux = portMUX_INITIALIZER_UNLOCKED;
static volatile int32_t linkDiscReason = -1; // why the last link ended or attempt failed: HCI reason (0x13, 0x08,
                                             // 0x3e, ...), or -1 none yet;
                                             // a host-side (non-HCI) reason is stored as 0x1000 + NimBLE's code

static int onLinkEvent(struct ble_gap_event *ev, void *)
{
    if (ev->type == BLE_GAP_EVENT_CONNECT && ev->connect.status == 0)
    {
        int64_t now = esp_timer_get_time();
        portENTER_CRITICAL(&linkMux);
        int slot = -1;
        for (int i = 0; i < HIL_LINK_SLOTS; i++)
        {
            if (links[i].handle == ev->connect.conn_handle) slot = i;  // a handle reused without its disconnect
            else if (slot < 0 && links[i].handle == BLE_HS_CONN_HANDLE_NONE) slot = i;
        }
        if (slot >= 0) links[slot] = {ev->connect.conn_handle, now};
        portEXIT_CRITICAL(&linkMux);
        linkCount = linkCount + 1;
    }
    else if (ev->type == BLE_GAP_EVENT_CONNECT)
    {
        // An attempt that never established (0x3e, ...): its reason, and the live links stay as they were.
        int r = ev->connect.status;
        linkDiscReason = r >= BLE_HS_ERR_HCI_BASE ? r - BLE_HS_ERR_HCI_BASE : 0x1000 + r;
    }
    else if (ev->type == BLE_GAP_EVENT_DISCONNECT)
    {
        int r = ev->disconnect.reason;
        linkDiscReason = r >= BLE_HS_ERR_HCI_BASE ? r - BLE_HS_ERR_HCI_BASE : 0x1000 + r;
        portENTER_CRITICAL(&linkMux);
        for (int i = 0; i < HIL_LINK_SLOTS; i++)
            if (links[i].handle == ev->disconnect.conn.conn_handle) links[i].handle = BLE_HS_CONN_HANDLE_NONE;
        portEXIT_CRITICAL(&linkMux);
    }
    return 0;
}

// When the oldest live link came up, or -1 with none: link_ms=.
static int64_t oldestLinkUs()
{
    int64_t since = -1;
    if (!linksInit) return since;  // before linkWatchStart(): the table's zeroes aren't free slots yet
    HilLink copy[HIL_LINK_SLOTS];
    portENTER_CRITICAL(&linkMux);
    for (int i = 0; i < HIL_LINK_SLOTS; i++) copy[i] = links[i];
    portEXIT_CRITICAL(&linkMux);
    // Each entry confirmed (outside the spinlock: ble_gap_conn_find takes the host lock): linkWatchStart()'s backfill
    // can put back a handle whose disconnect landed between its check and its write.
    for (const HilLink &l : copy)
    {
        struct ble_gap_conn_desc desc;
        if (l.handle == BLE_HS_CONN_HANDLE_NONE || ble_gap_conn_find(l.handle, &desc) != 0) continue;
        if (since < 0 || l.sinceUs < since) since = l.sinceUs;
    }
    return since;
}

static int liveLinks(uint16_t *out, int max)
{
    uint16_t seen[HIL_LINK_SLOTS + CONFIG_BT_NIMBLE_MAX_CONNECTIONS];
    int n = 0;
    auto add = [&](uint16_t h) {
        if (h == BLE_HS_CONN_HANDLE_NONE || n >= (int)(sizeof seen / sizeof seen[0])) return;
        for (int i = 0; i < n; i++)
            if (seen[i] == h) return;
        struct ble_gap_conn_desc desc;
        if (ble_gap_conn_find(h, &desc) == 0) seen[n++] = h;
    };
    NimBLEServer *server = NimBLEDevice::getServer();
    if (server)
        for (uint16_t h : server->getPeerDevices()) add(h);
    if (linksInit)
    {
        uint16_t table[HIL_LINK_SLOTS];
        portENTER_CRITICAL(&linkMux);  // copied out: ble_gap_conn_find takes the host lock, not under a spinlock
        for (int i = 0; i < HIL_LINK_SLOTS; i++) table[i] = links[i].handle;
        portEXIT_CRITICAL(&linkMux);
        for (uint16_t h : table) add(h);
    }
    for (int i = 0; i < n && i < max; i++) out[i] = seen[i];
    return n;
}

// Once, as soon as NimBLE is up (BEGIN starts it): from loop(), like allowApply().
static void linkWatchStart()
{
    if (linkListening || !NimBLEDevice::isInitialized()) return;
    if (!linksInit)
    {
        for (int i = 0; i < HIL_LINK_SLOTS; i++) links[i].handle = BLE_HS_CONN_HANDLE_NONE;
        linksInit = true;
    }
    linkListening = ble_gap_event_listener_register(&linkListener, onLinkEvent, nullptr) == 0;
    if (!linkListening) return;
    // A host that connected before the listener (a bonded one reconnects within ms of boot) goes in now, timed from
    // here: its link_ms starts late rather than reading na.
    NimBLEServer *server = NimBLEDevice::getServer();
    if (!server) return;
    int64_t now = esp_timer_get_time();
    for (uint16_t h : server->getPeerDevices())
    {
        struct ble_gap_conn_desc desc;
        if (ble_gap_conn_find(h, &desc) != 0) continue;
        portENTER_CRITICAL(&linkMux);
        int slot = -1;
        bool have = false;
        for (int i = 0; i < HIL_LINK_SLOTS; i++)
        {
            if (links[i].handle == h) have = true;
            else if (slot < 0 && links[i].handle == BLE_HS_CONN_HANDLE_NONE) slot = i;
        }
        if (!have && slot >= 0) links[slot] = {h, now};
        portEXIT_CRITICAL(&linkMux);
    }
}

#if HIL_USB_CONSOLE
// Times since boot usbConsoleNudge() got a stuck console going: STATS? usb_nudge=.
static uint32_t usbNudges = 0;
static int usbTxRoom = 0;  // the console's transmit buffer when empty, bytes (setup())

// A C3's console went silent on the Mac (2026-12-30 and 31) until replugged: commands still arrived, the replies
// stayed in the core's buffer. arduino-esp32 3.3.12's driver (HWCDC.cpp) moves that buffer on only from the "endpoint
// empty" interrupt, and that one had been lost: read over JTAG, the endpoint was free, the interrupt enabled and none
// pending. Nothing raises it again, as writing only enables it. Sending an (empty) packet does, so this sends one when
// output waits, the endpoint is free and nothing has moved for HIL_USB_NUDGE_MS. A host that has stopped reading
// doesn't look like that: its unread packet keeps the endpoint busy.
static const uint32_t HIL_USB_NUDGE_MS = 250;
static void usbConsoleNudge()
{
    static int lastRoom = -1;
    static uint32_t since = 0;
    int room = Serial.availableForWrite();
    uint32_t now = millis();
    if (room >= usbTxRoom || room != lastRoom || !usb_serial_jtag_ll_txfifo_writable() || !Serial.isPlugged())
    {
        lastRoom = room;
        since = now;
        return;
    }
    if (now - since < HIL_USB_NUDGE_MS) return;
    since = now;
    usb_serial_jtag_ll_txfifo_flush();
    usbNudges++;
}
#endif

// STATS <shared fields> conn=<0|1> stack_loop=<b> stack_ble=<b|na> reports=<n> rssi=<dBm|na> links=<n>
//       link_ms=<ms|na> disc=<0xNN|hsN|na> adv_rescue=<n> adv=<0|1> peers=<n> live=<n>
//       adv_refresh=<n> adv_refresh_err=<n> [usb_nudge=<n>] took_us=<us>
// The loop task polls serial without sleeping, so its core reads ~100% busy whatever BLE is doing: bt= is the number
// that tracks BLE load. Takes ~5 ms on the MCU (it walks the task list), so the host samples between tests.
static void printStats()
{
    int64_t t0 = esp_timer_get_time();
    char buf[480];
    int n = snprintf(buf, sizeof buf, "STATS ");
    n += hil_stats_body(&statsState, buf + n, sizeof buf - n, HIL_BT_TASKS);
    TaskHandle_t ble = xTaskGetHandle("nimble_host");
    char bleStack[16] = "na";
    if (ble) snprintf(bleStack, sizeof bleStack, "%u", (unsigned)uxTaskGetStackHighWaterMark(ble));
    n += snprintf(buf + n, sizeof buf - n, " conn=%d stack_loop=%u stack_ble=%s reports=%lu",
                  bleGamepad.isConnected() ? 1 : 0, (unsigned)uxTaskGetStackHighWaterMark(nullptr), bleStack,
                  (unsigned long)reportsSent);
    int rssi = linkRssi();
    if (n < (int)sizeof buf)
    {
        if (rssi == INT_MIN) n += snprintf(buf + n, sizeof buf - n, " rssi=na");
        else n += snprintf(buf + n, sizeof buf - n, " rssi=%d", rssi);
    }
    if (n < (int)sizeof buf)
    {
        int64_t since = oldestLinkUs();
        int32_t disc = linkDiscReason;
        n += snprintf(buf + n, sizeof buf - n, " links=%lu", (unsigned long)linkCount);
        if (n < (int)sizeof buf)
        {
            if (since >= 0)
                n += snprintf(buf + n, sizeof buf - n, " link_ms=%llu",
                              (unsigned long long)((esp_timer_get_time() - since) / 1000));
            else n += snprintf(buf + n, sizeof buf - n, " link_ms=na");
        }
        if (n < (int)sizeof buf)
        {
            if (disc < 0) n += snprintf(buf + n, sizeof buf - n, " disc=na");
            else if (disc >= 0x1000) n += snprintf(buf + n, sizeof buf - n, " disc=hs%ld", (long)(disc - 0x1000));
            else n += snprintf(buf + n, sizeof buf - n, " disc=0x%02lx", (unsigned long)disc);
        }
    }
    if (n < (int)sizeof buf) n += snprintf(buf + n, sizeof buf - n, " adv_rescue=%lu", (unsigned long)advRescues);
    // Advertising as NimBLE's host sees it, the server's peer count (what the library's room check reads) and the
    // links NimBLE's host has (liveLinks(), what advRescue(), ALLOW and banCheck() go by): the two ways a board can
    // stay dark while linked.
    if (n < (int)sizeof buf && NimBLEDevice::isInitialized())
    {
        NimBLEServer *server = NimBLEDevice::getServer();
        n += snprintf(buf + n, sizeof buf - n, " adv=%d peers=%d live=%d",
                      NimBLEDevice::getAdvertising()->isAdvertising() ? 1 : 0,
                      server ? (int)server->getConnectedCount() : 0, liveLinks(nullptr, 0));
    }
    else if (n < (int)sizeof buf) n += snprintf(buf + n, sizeof buf - n, " adv=na peers=na live=na");
    if (n < (int)sizeof buf)
        n += snprintf(buf + n, sizeof buf - n, " adv_refresh=%lu adv_refresh_err=%lu", (unsigned long)advRefreshes,
                      (unsigned long)advRefreshErrs);
#if HIL_USB_CONSOLE
    if (n < (int)sizeof buf) n += snprintf(buf + n, sizeof buf - n, " usb_nudge=%lu", (unsigned long)usbNudges);
#endif
    if (n < (int)sizeof buf)
        snprintf(buf + n, sizeof buf - n, " took_us=%lu", (unsigned long)(esp_timer_get_time() - t0));
    Serial.println(buf);
}

// TASKS span_ms=<n> <task>:<cpu %>:<least free stack> ... -- a one-line "top" since the previous TASKS?.
static void printTasks()
{
    static char buf[HIL_STATS_TASKS_BUF];
    if (hil_stats_tasks(&tasksWindow, buf, sizeof buf) < 0)
    {
        reply("ERR tasks");
        return;
    }
    Serial.printf("TASKS %s\n", buf);
}

// Two opt-in status LEDs, both off unless configured. Wiring guide: docs/rig-hardware.md; finding a desk board's LED
// over serial: docs/desktop/firmware.md.
//
// Activity LED: which GPIO, what kind and which polarity are settings, so one prebuilt image fits any board. The build
// gives the default (-D HIL_LED_PIN=<gpio>, plus -D HIL_LED_RGB for an RGB one, set per board from hil_config.toml or
// $HIL_LED_PIN_<BOARD>: never hardcoded here or in platformio.ini); without it the default is no LED. `LED PIN ...`
// stores another in NVS (ledLoad()) and applies it at once.
//
// Mono: one brief, non-blocking pulse per command handled, plus an explicit LED ON/OFF override for a wiring check
// with no BLE pairing needed. `INV` is for an LED wired to 3V3 (lit when the pin is LOW), e.g. a C3 SuperMini's. Must
// stay non-blocking -- this firmware also runs the --bench latency/throughput sweep, and a delay() here would skew
// exactly the timing numbers that measures.
//
// RGB: a WS2812-style addressable LED (the S3 DevKitC-1's onboard one is GPIO48 on v1.0 boards, GPIO38 on v1.1), and
// the one LED shows state *and* activity -- see RGB_* below and docs/rig-hardware.md "RGB status LED". rgbLedWrite()
// blocks for ~30-50us on the RMT peripheral, so ledPulse()/ledError() only record what to show; the write happens in
// ledService() from loop(), after the command (and its sendReport()) is done, and only when the colour changes.
enum LedKind : uint8_t { LED_NONE, LED_MONO, LED_RGB };
struct LedConfig
{
    LedKind kind;
    int gpio;
    bool inverted;  // mono only
};
#if defined(HIL_LED_PIN) && defined(HIL_LED_RGB)
static const LedConfig LED_DEFAULT = {LED_RGB, HIL_LED_PIN, false};
#elif defined(HIL_LED_PIN)
static const LedConfig LED_DEFAULT = {LED_MONO, HIL_LED_PIN, false};
#else
static const LedConfig LED_DEFAULT = {LED_NONE, -1, false};
#endif
static LedConfig led = LED_DEFAULT;
static bool ledStored = false;  // `led` came from NVS, not the build

// A GPIO `LED PIN` may take over: an output that isn't the flash's, the console's or the USB port's. Driving one of
// those would hang the board or cut off the serial channel needed to undo it, and the setting outlives a restart.
static bool ledPinUsable(int pin)
{
    // The range first: the IDF macro shifts a 64-bit mask by the pin, so on an S3 pin 99 would read as pin 35.
    if (pin < 0 || pin >= GPIO_NUM_MAX || !GPIO_IS_VALID_OUTPUT_GPIO(pin)) return false;
#if CONFIG_IDF_TARGET_ESP32
    return !(pin == 1 || pin == 3 || (pin >= 6 && pin <= 11));  // UART0; flash
#elif CONFIG_IDF_TARGET_ESP32C3
    return pin <= 10;  // 11-17 flash, 18/19 USB, 20/21 UART0
#elif CONFIG_IDF_TARGET_ESP32S3
    return !(pin == 19 || pin == 20 || (pin >= 26 && pin <= 37) || pin == 43 || pin == 44);  // USB; flash/PSRAM; UART0
#else
    return true;
#endif
}

// "none" | "mono <gpio>" | "mono <gpio> inv" | "rgb <gpio>": LED?'s reply and the stored form.
static String ledText(const LedConfig &c)
{
    if (c.kind == LED_NONE) return "none";
    return String(c.kind == LED_RGB ? "rgb " : "mono ") + c.gpio + (c.inverted ? " inv" : "");
}

static void ledWriteMono(bool on) { digitalWrite(led.gpio, on != led.inverted ? HIGH : LOW); }

struct HilRgb
{
    uint8_t r, g, b;
    bool operator==(const HilRgb &o) const { return r == o.r && g == o.g && b == o.b; }
};
// Kept dim on purpose: a bare WS2812 at full drive is glaring on a desk.
static const HilRgb RGB_OFF = {0, 0, 0};
static const HilRgb RGB_ADVERTISING = {0, 0, 12};  // dim blue: booted, not connected
static const HilRgb RGB_CONNECTED = {0, 20, 0};    // green: BLE-connected (mirrors CONN?)
static const HilRgb RGB_ACTIVITY = {24, 24, 24};   // white flash: a command was handled
static const HilRgb RGB_ERROR = {40, 0, 0};        // red flash: a command replied ERR
static const HilRgb RGB_BOOTSLOT = {32, 20, 0};    // yellow/amber: BOOT <n> slot switch, about to restart
static const uint32_t LED_ACTIVITY_MS = 30;
static const uint32_t RGB_ERROR_MS = 200;

static uint32_t ledOffAtMs = 0;  // mono: when the pulse ends, 0 = no pulse showing
static HilRgb rgbShown = RGB_OFF;
static bool rgbShownValid = false;
static HilRgb rgbFlash = RGB_OFF;
// A flash is requested while a command runs, but its time only starts when
// ledService() can show it: a long command (BURST with a large gap) would
// otherwise use up the whole 30 ms before the LED is ever written.
static uint32_t rgbFlashPendingMs = 0;  // 0 = nothing requested
static uint32_t rgbFlashUntilMs = 0;    // 0 = no flash showing
static bool rgbFlashIsError = false;
static bool rgbOverride = false;
static HilRgb rgbOverrideColour = RGB_OFF;

static void rgbShow(const HilRgb &c)
{
    if (rgbShownValid && c == rgbShown) return;
    rgbLedWrite(led.gpio, c.r, c.g, c.b);
    rgbShown = c;
    rgbShownValid = true;
}

static void rgbRequestFlash(const HilRgb &c, uint32_t ms, bool isError)
{
    rgbFlash = c;
    rgbFlashPendingMs = ms;
    rgbFlashIsError = isError;
}

// Start driving `led`, dark.
static void ledSetup()
{
    ledOffAtMs = 0;
    rgbFlashPendingMs = 0;
    rgbFlashUntilMs = 0;
    rgbFlashIsError = false;
    rgbOverride = false;
    rgbShownValid = false;
    if (led.kind == LED_RGB) rgbShow(RGB_OFF);
    if (led.kind != LED_MONO) return;
    pinMode(led.gpio, OUTPUT);
    ledWriteMono(false);
}

// Drive another LED: the old one goes dark and its pin is let go.
static void ledUse(const LedConfig &next)
{
    if (led.kind == LED_RGB) rgbShow(RGB_OFF);
    if (led.kind == LED_MONO) ledWriteMono(false);
    if (led.kind != LED_NONE && led.gpio != next.gpio && ledPinUsable(led.gpio)) pinMode(led.gpio, INPUT);
    led = next;
    ledSetup();
}

// The stored setting, if there is one this chip can use.
static void ledLoad()
{
    Preferences p;
    if (!p.begin("hil", false)) return;
    const String v = p.getString("led", "");
    p.end();
    LedConfig c = {LED_NONE, -1, false};
    if (v.startsWith("mono ") || v.startsWith("rgb "))
    {
        c.kind = v[0] == 'r' ? LED_RGB : LED_MONO;
        c.gpio = v.substring(v.indexOf(' ') + 1).toInt();
        c.inverted = c.kind == LED_MONO && v.endsWith(" inv");
        if (!ledPinUsable(c.gpio)) return;
    }
    else if (v != "none")
        return;
    led = c;
    ledStored = true;
}

// Any command ends a manual LED override (LED ON/OFF/<r g b>): the override
// is for a wiring check from miniterm, not something a test run can leave
// stuck on. The LED command itself re-applies its override after this.
static void ledPulse()
{
    if (led.kind == LED_MONO)
    {
        ledWriteMono(true);
        ledOffAtMs = (millis() + LED_ACTIVITY_MS) | 1;  // | 1: never 0, which means "no pulse"
    }
    if (led.kind != LED_RGB) return;
    rgbOverride = false;
    // Don't let the next command's white flash cut an error flash short.
    if (rgbFlashIsError && (rgbFlashPendingMs || rgbFlashUntilMs)) return;
    rgbRequestFlash(RGB_ACTIVITY, LED_ACTIVITY_MS, false);
}

static void ledError()
{
    if (led.kind == LED_RGB) rgbRequestFlash(RGB_ERROR, RGB_ERROR_MS, true);
}

static void ledService()
{
    if (led.kind == LED_NONE) return;
    uint32_t now = millis();
    if (led.kind == LED_MONO)
    {
        if (ledOffAtMs && (int32_t)(now - ledOffAtMs) >= 0)
        {
            ledWriteMono(false);
            ledOffAtMs = 0;
        }
        return;
    }
    if (rgbFlashPendingMs)
    {
        rgbFlashUntilMs = (now + rgbFlashPendingMs) | 1;  // | 1: never 0, which means "no flash"
        rgbFlashPendingMs = 0;
    }
    else if (rgbFlashUntilMs && (int32_t)(now - rgbFlashUntilMs) >= 0)
    {
        rgbFlashUntilMs = 0;
        rgbFlashIsError = false;
    }
    if (rgbOverride) rgbShow(rgbOverrideColour);
    else if (rgbFlashUntilMs) rgbShow(rgbFlash);
    else rgbShow(bleGamepad.isConnected() ? RGB_CONNECTED : RGB_ADVERTISING);
}

// On a single-colour LED any non-zero colour is "on".
static void ledSet(uint8_t r, uint8_t g, uint8_t b)
{
    if (led.kind == LED_MONO)
    {
        ledWriteMono(r | g | b);
        ledOffAtMs = 0;
        return;
    }
    rgbOverride = true;
    rgbOverrideColour = {r, g, b};
    rgbFlashPendingMs = 0;
    rgbFlashUntilMs = 0;
    rgbFlashIsError = false;
}

// Shown synchronously: BOOT restarts straight after, loop() never runs again.
static void ledBootSlot()
{
    if (led.kind == LED_RGB) rgbShow(RGB_BOOTSLOT);
}

// LED PIN <gpio> [INV] | LED PIN RGB<gpio> | LED PIN NONE | LED PIN DEFAULT (the build's own setting)
static void ledPinCommand(const String *t, int n)
{
    if (n < 3 || n > 4) { reply("ERR args"); return; }
    String v = t[2];
    v.toUpperCase();
    LedConfig next = {LED_NONE, -1, false};
    if (v == "DEFAULT")
        next = LED_DEFAULT;
    else if (v != "NONE")
    {
        next.kind = v.startsWith("RGB") ? LED_RGB : LED_MONO;
        if (next.kind == LED_RGB) v = v.substring(3);
        bool digits = v.length() >= 1 && v.length() <= 2;
        for (unsigned k = 0; digits && k < v.length(); k++) digits = isDigit(v[k]);
        if (!digits) { reply("ERR args"); return; }
        next.gpio = v.toInt();
    }
    if (n == 4)
    {
        if (!t[3].equalsIgnoreCase("INV") || next.kind != LED_MONO || v == "DEFAULT") { reply("ERR args"); return; }
        next.inverted = true;
    }
    if (v != "DEFAULT" && next.kind != LED_NONE && !ledPinUsable(next.gpio)) { reply("ERR range"); return; }
    if (!identityStore("led", v == "DEFAULT" ? String("") : ledText(next))) { reply("ERR nvs"); return; }
    ledStored = v != "DEFAULT";
    ledUse(next);
    Serial.printf("OK led=%s\n", ledText(led).c_str());
}

// Battery sweep (-D HIL_BATTERY_SWEEP_MS=<ms>, opt-in, off in rig builds):
// steps the battery level 100 -> 0 -> 100 by 10 every <ms>, so a host's
// battery indicator visibly moves -- a quick "the link is live, not stuck"
// check on a desktop. Any BATTERY <n> pauses it (tests need a fixed level);
// BATTERY SWEEP resumes it. A reboot starts it again.
#if defined(HIL_BATTERY_SWEEP_MS) && HIL_BATTERY_SWEEP_MS > 0
static bool sweepOn = true;
static int sweepLevel = 100;
static int sweepStep = -10;
static uint32_t sweepLast = 0;
static void batterySweepService()
{
    if (!sweepOn || millis() - sweepLast < (uint32_t)HIL_BATTERY_SWEEP_MS) return;
    sweepLast = millis();
    if (!bleGamepad.isConnected()) return;
    sweepLevel += sweepStep;
    if (sweepLevel <= 0 || sweepLevel >= 100)
    {
        sweepLevel = sweepLevel <= 0 ? 0 : 100;
        sweepStep = -sweepStep;
    }
    bleGamepad.setBatteryLevel(sweepLevel);
#if HIL_SINPUT
    sendRpt(); // as BATTERY: SInput's level only moves with an input report
#endif
}
#else
static void batterySweepService() {}
#endif

// Connection LED (HIL_CONN_LED_PIN): steady on while bonded+connected over
// BLE, off otherwise -- mirrors what CONN? reports. State-driven only, no
// serial override: unlike the activity LED there's nothing useful to fake,
// so verify wiring by actually pairing rather than a manual command.
#if defined(HIL_CONN_LED_PIN)
static bool connLedOn = false;

static void connLedSetup() { pinMode(HIL_CONN_LED_PIN, OUTPUT); digitalWrite(HIL_CONN_LED_PIN, LOW); }

static void connLedService()
{
    bool connected = bleGamepad.isConnected();
    if (connected == connLedOn) return;
    digitalWrite(HIL_CONN_LED_PIN, connected ? HIGH : LOW);
    connLedOn = connected;
}
#else
static void connLedSetup() {}
static void connLedService() {}
#endif

static int axisIndex(const String &name)
{
    for (int i = 0; i < 8; i++)
        if (name == HIL_AXIS_TOKENS[i]) return i;
    return -1;
}

// The last value sent for each axis (applyAxis() index), for STATE?.
static int16_t axisValue[8] = {};

static void applyAxis(int idx, int16_t v)
{
    if (idx >= 0 && idx < 8) axisValue[idx] = v;
    switch (idx)
    {
    case 0: bleGamepad.setX(v); break;
    case 1: bleGamepad.setY(v); break;
    case 2: bleGamepad.setZ(v); break;
    case 3: bleGamepad.setRX(v); break;
    case 4: bleGamepad.setRY(v); break;
    case 5: bleGamepad.setRZ(v); break;
    case 6: bleGamepad.setSlider1(v); break;
    case 7: bleGamepad.setSlider2(v); break;
    }
}

static void applyHat(int idx, signed char dir)
{
    switch (idx)
    {
    case 1: bleGamepad.setHat1(dir); break;
    case 2: bleGamepad.setHat2(dir); break;
    case 3: bleGamepad.setHat3(dir); break;
    case 4: bleGamepad.setHat4(dir); break;
    }
}

// Split "PART0 PART1 .. PARTn" -> up to HIL_MAX_TOKENS tokens. Returns count.
static const int HIL_MAX_TOKENS = 8;  // MOTION takes 7
static int tokenize(const String &s, String out[HIL_MAX_TOKENS])
{
    int n = 0, start = 0;
    while (n < HIL_MAX_TOKENS && start < (int)s.length())
    {
        int sp = s.indexOf(' ', start);
        if (sp < 0) sp = s.length();
        out[n++] = s.substring(start, sp);
        start = sp + 1;
    }
    return n;
}

// Parse up to `max` bytes of hex ("AABBCC") into out. Returns count, -1 on bad.
static int hexToBytes(const String &s, uint8_t *out, int max)
{
    int len = s.length();
    if (len % 2) return -1;
    int n = len / 2;
    if (n > max) return -1;
    for (int i = 0; i < n; i++)
    {
        char hi = s[2 * i], lo = s[2 * i + 1];
        int v = 0;
        for (char c : {hi, lo})
        {
            v <<= 4;
            if (c >= '0' && c <= '9') v |= c - '0';
            else if (c >= 'A' && c <= 'F') v |= c - 'A' + 10;
            else if (c >= 'a' && c <= 'f') v |= c - 'a' + 10;
            else return -1;
        }
        out[i] = (uint8_t)v;
    }
    return n;
}

static void printBytesHex(const char *tag, bool recv, const uint8_t *d, int n)
{
    Serial.printf("%s recv=%d ", tag, recv ? 1 : 0);
    for (int i = 0; i < n; i++) Serial.printf("%02X", d[i]);
    Serial.println();
}

// "name,name" of the enabled flags, or "none".
static void namesCsv(char *buf, size_t buflen, const char *const names[], const bool enabled[], int n)
{
    buf[0] = '\0';
    size_t used = 0;
    for (int i = 0; i < n; i++)
    {
        if (!enabled[i]) continue;
        int w = snprintf(buf + used, buflen - used, "%s%s", used ? "," : "", names[i]);
        if (w > 0) used += w;
    }
    if (!used) snprintf(buf, buflen, "none");
}

static const char *const HIL_SPECIAL_TOKENS[8] = {"start", "select", "menu", "home", "back", "volinc", "voldec", "volmute"};
static const bool HIL_SPECIAL_ON[8] = {HIL_SP_START, HIL_SP_SELECT, HIL_SP_MENU, HIL_SP_HOME,
                                       HIL_SP_BACK, HIL_SP_VOLINC, HIL_SP_VOLDEC, HIL_SP_VOLMUTE};
static const char *const HIL_SIM_TOKENS[5] = {"rudder", "throttle", "accelerator", "brake", "steering"};
static const bool HIL_SIM_ON[5] = {HIL_SIM_RUDDER, HIL_SIM_THROTTLE, HIL_SIM_ACCELERATOR, HIL_SIM_BRAKE, HIL_SIM_STEERING};

static void applySim(int idx, int16_t v)
{
    switch (idx)
    {
    case 0: bleGamepad.setRudder(v); break;
    case 1: bleGamepad.setThrottle(v); break;
    case 2: bleGamepad.setAccelerator(v); break;
    case 3: bleGamepad.setBrake(v); break;
    case 4: bleGamepad.setSteering(v); break;
    }
}

static void printAxesCsv(char *buf, size_t buflen)
{
    buf[0] = '\0';
    size_t used = 0;
    for (int i = 0; i < 8; i++)
    {
        if (!hilAxisEnabled(i)) continue;
        int w = snprintf(buf + used, buflen - used, "%s%s",
                         used ? "," : "", HIL_AXIS_TOKENS[i]);
        if (w > 0) used += w;
    }
}

// HELP: the commands, as "# " lines (which scripts ignore), then OK.
static void printHelp()
{
    static const char *const lines[] = {
        "# PING | HELP | ID? | NAME? | NAME <name>|- | IDENT? | SETTINGS? | FACTORYRESET | REBOOT",
        "# CONFIG? | DIS? | PNP? | RSIZE? | RMAP? | STATE? | ADDR? | CONN? | BONDS? | CLEARBONDS | PEERINFO? | SEC? | BEGIN",
        "# ALLOW <addr,..>|- | BAN <addr>|CURRENT|- | UNBAN <addr> | BAN?",
        "# PRESS|RELEASE|TPRESS|TRELEASE <n> | BURST <n> <count> <gap_us> | SPECIAL PRESS|RELEASE <n>",
        "# AXIS <x|y|z|rx|ry|rz|s1|s2> <int16> | HAT <n> <0-8> | SIM <control> <int16> | RESET",
        "# BATTERY <0-100>|SWEEP|SWEEP? | POWERSTATE <info> <discharging> <charging> <level> | FEATURE? | FEATURE SET <hex> | OUTPUT?",
        "# MOTION <gx> <gy> <gz> <ax> <ay> <az> | TOUCH <0|1> <x> <y> <p> | RUMBLE? | RGB? | PLED? | HEARTBEAT <ms>|? (sinput)",
        "# SLOTS? | BOOT <n> [WIPE] | TEMP? | STATS? | TASKS? | LED? | LED ON|OFF | LED <r> <g> <b>",
        "# LED PIN <gpio> [INV] | LED PIN RGB<gpio> | LED PIN NONE|DEFAULT (stored)",
        "# a command this profile leaves out replies ERR disabled: CONFIG? says what it has",
        "# docs/serial-protocol.md has the replies",
    };
    for (const char *l : lines) Serial.println(l);
    reply("OK");
}

// STATE?: the gamepad state the serial commands have set, in the POG firmware's
// format: buttons as a hex bitmask (bit 0 = button 1), then the enabled axes.
static void printState()
{
    // At least two digits (as POG prints), plus the terminator.
    constexpr int kDigits = (HIL_BUTTON_COUNT + 3) / 4 < 2 ? 2 : (HIL_BUTTON_COUNT + 3) / 4;
    char hex[kDigits + 1];
    const int digits = kDigits;
    for (int d = 0; d < digits; d++)
    {
        int nibble = 0;
        int base = (digits - 1 - d) * 4;  // button index (0-based) of this digit's lowest bit
        for (int k = 0; k < 4; k++)
        {
            int b = base + k + 1;
            if (b <= HIL_BUTTON_COUNT && bleGamepad.isPressed(b)) nibble |= 1 << k;
        }
        hex[d] = "0123456789abcdef"[nibble];
    }
    hex[digits] = '\0';
    // Leading zeros beyond two digits say nothing: drop them, as POG's %02lx does.
    const char *h = hex;
    while (h[0] == '0' && strlen(h) > 2) h++;
    char line[200];
    int used = snprintf(line, sizeof line, "STATE src=serial buttons=0x%s", h);
    for (int i = 0; i < 8; i++)
    {
        if (!hilAxisEnabled(i) || used < 0 || used >= (int)sizeof line) continue;
        used += snprintf(line + used, sizeof line - used, " %s=%d", HIL_AXIS_TOKENS[i], axisValue[i]);
    }
    Serial.println(line);
}

// What a board whose Bluetooth didn't start still answers: enough to identify it and get it onto another build.
static bool needsNoBle(const String &c)
{
    static const char *const names[] = {"PING", "HELP", "ID?", "NAME?", "IDENT?", "REBOOT", "FACTORYRESET", "SLOTS?", "BOOT"};
    for (const char *name : names)
        if (c == name) return true;
    return false;
}

static void handle(const String &cmd)
{
    String t[HIL_MAX_TOKENS];
    int n = tokenize(cmd, t);
    if (n == 0) return;
    const String &c = t[0];
    ledPulse();

    if (!bleStarted && !needsNoBle(c)) { reply("ERR ble not started"); return; }

    if (c == "PING") { reply("PONG"); return; }

    if (c == "HELP") { printHelp(); return; }

    if (c == "STATE?") { printState(); return; }

    if (c == "REBOOT")
    {
        // A plain restart: everything the runner stores (name, accept and ban lists, bonds) is in NVS already.
        reply("OK");
        Serial.flush();
        delay(100);
        ESP.restart();
        return;
    }

    if (c == "ID?")
    {
        Serial.printf("ID hil_runner profile=%s board=%s built=%s %s\n",
                      HIL_PROFILE_NAME, HIL_BOARD_NAME, __DATE__, __TIME__);
        return;
    }

    if (c == "NAME?")
    {
        // The advertised BLE name (getDeviceName()) -- so the host knows exactly
        // which device to pair without guessing from board/profile.
        Serial.printf("NAME %s\n", bleGamepad.getDeviceName().c_str());
        return;
    }

    if (c == "IDENT?")
    {
        Serial.printf("IDENT stored=%d allow=%s ban=%s\n", storedName.length() ? 1 : 0,
                      allowList.length() ? allowList.c_str() : "-", banList.length() ? banList.c_str() : "-");
        return;
    }

    if (c == "SETTINGS?")
    {
        // One line with every setting: the build, the running OTA slot, the stored identity and the bonds. The name
        // goes last, as it may contain spaces: everything after "name=" is the name. led= is LED?'s reply with ':' for
        // the spaces (mono:8:inv).
        String ledField = ledText(led);
        ledField.replace(' ', ':');
        Serial.printf("SETTINGS board=%s profile=%s slot=%d bonds=%d allow=%s ban=%s led=%s led_stored=%d stored=%d name=%s\n",
                      HIL_BOARD_NAME, HIL_PROFILE_NAME, hil_slot_index(esp_ota_get_running_partition()),
                      NimBLEDevice::getNumBonds(), allowList.length() ? allowList.c_str() : "-",
                      banList.length() ? banList.c_str() : "-", ledField.c_str(), ledStored ? 1 : 0,
                      storedName.length() ? 1 : 0, bleGamepad.getDeviceName().c_str());
        return;
    }

    if (c == "FACTORYRESET")
    {
        // Back to the built-in defaults: erase the whole NVS partition -- the stored name and LED, the host accept list and
        // every bond -- and restart, the way BOOT <n> WIPE does (a raw erase, then a restart before anything writes
        // the old state back). The OTA slot to boot isn't in NVS: the board comes back on the same slot.
        const esp_partition_t *nvs =
            esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_NVS, "nvs");
        if (!nvs || esp_partition_erase_range(nvs, 0, nvs->size) != ESP_OK) { reply("ERR nvs"); return; }
        reply("OK factoryreset restarting");
        Serial.flush();
        delay(100);
        ESP.restart();
        return;
    }

    if (c == "NAME")
    {
        // The rest of the line, spaces included: "NAME HILpad pi4dev".
        String v = cmd.substring(4);
        v.trim();
        if (v.isEmpty()) { reply("ERR args"); return; }
        if (v == "-") v = "";
        if (v.length() > HIL_NAME_MAX) { reply("ERR range"); return; }
        for (size_t i = 0; i < v.length(); i++)
            if (v[i] < 0x20 || v[i] > 0x7e) { reply("ERR args"); return; }
        if (v == storedName)
        {
            Serial.printf("OK name=%s unchanged\n", bleGamepad.getDeviceName().c_str());
            return;
        }
        if (!identityStore("name", v)) { reply("ERR nvs"); return; }
        Serial.printf("OK name=%s restarting\n", v.length() ? v.c_str() : builtInName().c_str());
        Serial.flush();
        delay(100);
        ESP.restart();
        return;
    }

    if (c == "BAN?")
    {
        Serial.printf("BAN %s\n", banList.length() ? banList.c_str() : "-");
        return;
    }

    if (c == "BAN" || c == "UNBAN")
    {
        if (n != 2) { reply("ERR args"); return; }
        String v = t[1];
        v.toUpperCase();
        String next = banList;
        if (c == "BAN" && v == "-")
            next = "";
        else
        {
            if (c == "BAN" && v == "CURRENT")
            {
                // by handle (liveLinkHandle()): getPeerInfo()'s slot bug would ban 00:00:00:00:00:00
                const uint16_t handle = liveLinkHandle();
                if (handle == BLE_HS_CONN_HANDLE_NONE) { reply("ERR notconnected"); return; }
                v = upperAddr(NimBLEDevice::getServer()->getPeerInfoByHandle(handle).getIdAddress());
                // the link dropped between the two lookups: the record reads all zeros, and no host has that address
                if (v == "00:00:00:00:00:00") { reply("ERR notconnected"); return; }
            }
            if (!validAddr(v)) { reply("ERR args"); return; }
            String list = "," + banList + ",";
            if (c == "BAN" && !inList(banList, v))
            {
                int count = banList.length() ? 1 : 0;
                for (size_t i = 0; i < banList.length(); i++) count += banList[i] == ',';
                if (count >= HIL_ALLOW_MAX) { reply("ERR range"); return; }
                next = banList.length() ? banList + "," + v : v;
            }
            else if (c == "UNBAN")
            {
                list.replace("," + v + ",", ",");
                next = list.substring(1, list.length() - 1);
                if (next == ",") next = "";
            }
        }
        if (!identityStore("ban", next)) { reply("ERR nvs"); return; }
        banList = next;
        Serial.printf("OK ban=%s\n", banList.length() ? banList.c_str() : "-");
        banCheck();
        return;
    }

    if (c == "ALLOW")
    {
        if (n != 2) { reply("ERR args"); return; }
        String v = t[1] == "-" ? String("") : t[1];
        v.toUpperCase();
        if (v.endsWith(",")) { reply("ERR args"); return; }  // an empty last address
        int count = 0;
        for (int from = 0; from < (int)v.length();)
        {
            int comma = v.indexOf(',', from);
            String a = v.substring(from, comma < 0 ? v.length() : comma);
            if (!validAddr(a)) { reply("ERR args"); return; }
            if (++count > HIL_ALLOW_MAX) { reply("ERR range"); return; }
            from = comma < 0 ? v.length() : comma + 1;
        }
        if (!identityStore("allow", v)) { reply("ERR nvs"); return; }
        allowList = v;
        // Pending only if NimBLE has another list: the soak's reconnect puts the old list back while the host may
        // still be connected, and a pending list keeps advertising off until it disconnects (allowApply()).
        allowPending = allowList != allowLoaded;
        if (!allowPending && advHeld)
        {
            // This list cancels the one allowApply() held advertising off for: advertise again now, as the library
            // does with a host connected (for more), not 2 s later as a rescue.
            advHeld = false;
            if (liveLinks(nullptr, 0) < CONFIG_BT_NIMBLE_MAX_CONNECTIONS) NimBLEDevice::getAdvertising()->start();
        }
        allowApply();
        Serial.printf("OK allow=%s\n", allowList.length() ? allowList.c_str() : "-");
        return;
    }

    if (c == "ADDR?")
    {
        // This board's own BLE address, so an observer that filters by address (Bluepad32's
        // `allow <addr>`) can be pointed at whichever board plays the gamepad in a rotation.
        Serial.printf("ADDR %s\n", NimBLEDevice::getAddress().toString().c_str());
        return;
    }

    if (c == "SLOTS?")
    {
        // OTA app slots (multi-slot layout, docs/multislot-ota.md): which one runs, which boots next, and each
        // slot's image digest, so the host can check them against the multislot bundle's manifest.
        static char buf[HIL_SLOTS_LINE];
        hil_slots_describe(buf, sizeof(buf));
        Serial.printf("SLOTS %s\n", buf);
        return;
    }

    if (c == "BOOT")
    {
        // BOOT <n> [WIPE]: boot OTA slot n next (WIPE: erase NVS -- bonds -- too), reply OK, restart.
        if (n < 2 || n > 3 || (n > 2 && t[2] != "WIPE") || t[1].length() != 1 || !isDigit(t[1][0]))
        {
            reply("ERR args");
            return;
        }
        const char *err = hil_slots_set_boot(t[1].toInt(), n > 2);
        if (err) { Serial.printf("ERR %s\n", err); ledError(); return; }
        ledBootSlot();
        reply("OK");
        Serial.flush();
        delay(20);
        hil_slots_restart();
        return;
    }

    if (c == "CONFIG?")
    {
        char axes[40], specials[64], sims[48];
        printAxesCsv(axes, sizeof(axes));
        namesCsv(specials, sizeof(specials), HIL_SPECIAL_TOKENS, HIL_SPECIAL_ON, 8);
        namesCsv(sims, sizeof(sims), HIL_SIM_TOKENS, HIL_SIM_ON, 5);
        Serial.printf("CONFIG buttons=%d hats=%d axes=%s special=%s sim=%s "
                      "axesMin=%d axesMax=%d vid=%04X pid=%04X ver=%04X "
                      "reportId=%d feat=%d out=%d profile=%s libsha=%s\n",
                      HIL_BUTTON_COUNT, HIL_HAT_COUNT, axes,
                      HIL_SINPUT ? "start,select,home" : specials, sims,
                      (int)bleGamepadConfig.getAxesMin(), (int)bleGamepadConfig.getAxesMax(),
                      bleGamepadConfig.getVid(), bleGamepadConfig.getPid(), bleGamepadConfig.getGuidVersion(),
                      bleGamepadConfig.getHidReportId(),
                      HIL_FEATURE_REPORT_LEN, HIL_OUTPUT_REPORT_LEN, HIL_PROFILE_NAME, HIL_LIB_SHA);
        return;
    }

    if (c == "DIS?")
    {
        Serial.printf("DIS model=%s serial=%s fw=%s hw=%s sw=%s mfr=%s\n",
                      bleGamepadConfig.getModelNumber(),
                      bleGamepadConfig.getSerialNumber(),
                      bleGamepadConfig.getFirmwareRevision(),
                      bleGamepadConfig.getHardwareRevision(),
                      bleGamepadConfig.getSoftwareRevision(),
                      bleGamepad.getDeviceManufacturer().c_str());
        return;
    }

    if (c == "PNP?")
    {
        Serial.printf("PNP vidsrc=1 vid=%04X pid=%04X ver=%04X\n",
                      bleGamepadConfig.getVid(), bleGamepadConfig.getPid(),
                      bleGamepadConfig.getGuidVersion());
        return;
    }

    if (c == "RSIZE?")
    {
        Serial.printf("RSIZE report=%d descriptor=%d\n",
                      bleGamepad.getHidReportSize(),
                      bleGamepad.getHidReportDescriptorSize());
        return;
    }

    if (c == "RMAP?")
    {
        // The HID report descriptor the library generated, as one hex string.
        // Host compares it against RSIZE?, the kernel's copy
        // (/sys/class/hidraw/.../report_descriptor) and a golden file.
        int len = bleGamepad.getHidReportDescriptorSize();
        const uint8_t *d = bleGamepad.getHidReportDescriptor();
        Serial.printf("RMAP %d ", len);
        for (int i = 0; i < len; i++) Serial.printf("%02X", d[i]);
        Serial.println();
        return;
    }

    if (c == "TEMP?")
    {
        // On-die temp sensor, hil_stats_temp_c() (hil_stats.h: 20-100 C range on
        // S3/C3, an uncalibrated ROM reading on the classic ESP32).
        float t = hil_stats_temp_c();
        if (!HIL_STATS_HAS_TEMP || isnan(t)) reply("ERR unsupported");
        else Serial.printf("TEMP %.1f\n", t);
        return;
    }

    if (c == "STATS?")
    {
        printStats();
        return;
    }

    if (c == "TASKS?")
    {
        printTasks();
        return;
    }

    if (c == "LED?")
    {
        // LED? -> LED rgb <gpio> | LED mono <gpio> [inv] | LED none: the activity LED in use, so a test knows whether
        // LED <r> <g> <b> applies.
        Serial.printf("LED %s\n", ledText(led).c_str());
        return;
    }

    if (c == "LED")
    {
        if (n >= 2 && t[1] == "PIN") { ledPinCommand(t, n); return; }
        // LED ON|OFF on any LED; LED <r> <g> <b> (0..255 each) on an RGB one.
        // Held until the next non-LED command (see ledPulse()).
        if (led.kind == LED_NONE) { reply("ERR unsupported"); return; }
        if (n == 2 && t[1] == "ON") { ledSet(64, 64, 64); reply("OK"); return; }
        if (n == 2 && t[1] == "OFF") { ledSet(0, 0, 0); reply("OK"); return; }
        if (n != 4) { reply("ERR args"); return; }
        if (led.kind != LED_RGB) { reply("ERR unsupported"); return; }
        int v[3];
        for (int i = 0; i < 3; i++)
        {
            // Every character a digit (String::toInt() would take "12junk" as 12), at most 3 of them.
            const String &tok = t[i + 1];
            bool digits = tok.length() >= 1 && tok.length() <= 3;
            for (unsigned k = 0; digits && k < tok.length(); k++) digits = isDigit(tok[k]);
            if (!digits) { reply("ERR args"); return; }
            v[i] = t[i + 1].toInt();
            if (v[i] < 0 || v[i] > 255) { reply("ERR range"); return; }
        }
        ledSet(v[0], v[1], v[2]);
        reply("OK");
        return;
    }

    // begin() runs in setup() (see there for why); BEGIN is now just a
    // readiness handshake the harness can rely on.
    if (c == "BEGIN")
    {
        reply("OK");
        return;
    }

    if (c == "CONN?")
    {
        reply(bleGamepad.isConnected() ? "CONN 1" : "CONN 0");
        return;
    }

    if (c == "BONDS?")
    {
        // Peers this board has a stored bond for. A leftover bond (e.g. from
        // stock "ESP32 BLE Gamepad" firmware, or a previous profile) makes the
        // host show a stale device and can auto-reconnect the wrong way --
        // CLEARBONDS drops them.
        int nb = NimBLEDevice::getNumBonds();
        Serial.printf("BONDS %d", nb);
        for (int i = 0; i < nb; i++)
            Serial.printf(" %s", NimBLEDevice::getBondedAddress(i).toString().c_str());
        Serial.println();
        return;
    }

    if (c == "CLEARBONDS")
    {
        // ble_store_clear() wipes the persistent security store (bonds + CCCDs)
        // in one shot -- more reliable here than iterating deleteBond(), which
        // can no-op if an address doesn't match the stored identity.
        int before = NimBLEDevice::getNumBonds();
        int rc = ble_store_clear();
        int after = NimBLEDevice::getNumBonds();
        Serial.printf("OK cleared=%d remaining=%d rc=%d\n", before - after, after, rc);
        return;
    }

    if (c == "PEERINFO?")
    {
        const uint16_t handle = liveLinkHandle();
        if (handle == BLE_HS_CONN_HANDLE_NONE) { reply("ERR notconnected"); return; }
        NimBLEConnInfo pi = NimBLEDevice::getServer()->getPeerInfoByHandle(handle);
        // the link dropped between the two lookups: the record reads all zeros (a live link's interval is >= 6)
        if (pi.getConnInterval() == 0) { reply("ERR notconnected"); return; }
        // interval in 1.25 ms units, timeout in 10 ms units -- host converts.
        Serial.printf("PEER interval=%u latency=%u timeout=%u mtu=%u\n",
                      (unsigned)pi.getConnInterval(), (unsigned)pi.getConnLatency(),
                      (unsigned)pi.getConnTimeout(), (unsigned)pi.getMTU());
        return;
    }

    if (c == "SEC?")
    {
        // The live link's security (liveLinkHandle()). host/tests/test_reconnect.py checks that a reconnect with a
        // kept bond comes back encrypted.
        struct ble_gap_conn_desc desc;
        const uint16_t handle = liveLinkHandle();
        if (handle == BLE_HS_CONN_HANDLE_NONE || ble_gap_conn_find(handle, &desc) != 0)
        {
            reply("ERR notconnected");
            return;
        }
        Serial.printf("SEC enc=%d auth=%d bonded=%d keysize=%u\n", desc.sec_state.encrypted ? 1 : 0,
                      desc.sec_state.authenticated ? 1 : 0, desc.sec_state.bonded ? 1 : 0,
                      (unsigned)desc.sec_state.key_size);
        return;
    }

    if (c == "PRESS" || c == "RELEASE" || c == "TPRESS" || c == "TRELEASE")
    {
        if (n < 2) { reply("ERR args"); return; }
        int b = t[1].toInt();
        if (b < 1 || b > HIL_BUTTON_COUNT) { reply("ERR range"); return; }
        bool down = (c == "PRESS" || c == "TPRESS");
        bool timed = (c == "TPRESS" || c == "TRELEASE");
        if (down) bleGamepad.press(b); else bleGamepad.release(b);
        uint32_t ts = micros();
        sendRpt();
        if (timed) Serial.printf("T %lu\n", (unsigned long)ts);
        else reply("OK");
        return;
    }

    if (c == "BURST")
    {
        // BURST <button> <count> <gap_us> -- toggle <button> <count> times,
        // one sendReport() per toggle, busy-waiting <gap_us> between. gap_us=0
        // means "as fast as the loop runs". Host counts the resulting evdev
        // key transitions to derive an effective report rate + drop count.
        if (n < 4) { reply("ERR args"); return; }
        int b = t[1].toInt();
        long count = t[2].toInt();
        long gap = t[3].toInt();
        if (b < 1 || b > HIL_BUTTON_COUNT) { reply("ERR range"); return; }
        if (count < 1 || count > HIL_BURST_MAX) { reply("ERR count"); return; }
        if (gap < 0 || gap > 1000000) { reply("ERR gap"); return; }
        uint32_t start = micros();
        for (long i = 0; i < count; i++)
        {
            if (i & 1) bleGamepad.release(b); else bleGamepad.press(b);
            sendRpt();
            if (gap) delayMicroseconds(gap);
            if ((i & 0x3F) == 0) yield();
        }
        uint32_t elapsed = micros() - start;
        bleGamepad.release(b);
        sendRpt();
        Serial.printf("BURST OK %ld %lu\n", count, (unsigned long)elapsed);
        return;
    }

    if (c == "SPECIAL")
    {
#if !HIL_SPECIALS
        reply("ERR disabled");
        return;
#endif
        if (n < 3) { reply("ERR args"); return; }
        int b = t[2].toInt();
        if (b < 0 || b > 7) { reply("ERR range"); return; }
        if (t[1] == "PRESS") bleGamepad.pressSpecialButton(b);
        else if (t[1] == "RELEASE") bleGamepad.releaseSpecialButton(b);
        else { reply("ERR subcmd"); return; }
        sendRpt();
        reply("OK");
        return;
    }

    if (c == "AXIS")
    {
        if (n < 3) { reply("ERR args"); return; }
        int idx = axisIndex(t[1]);
        if (idx < 0) { reply("ERR axis"); return; }
        if (!hilAxisEnabled(idx)) { reply("ERR disabled"); return; }
        applyAxis(idx, (int16_t)t[2].toInt());
        sendRpt();
        reply("OK");
        return;
    }

    if (c == "HAT")
    {
        if (n < 3) { reply("ERR args"); return; }
        int idx = t[1].toInt();
        int dir = t[2].toInt();
        if (HIL_HAT_COUNT == 0) { reply("ERR disabled"); return; }
        if (idx < 1 || idx > HIL_HAT_COUNT) { reply("ERR range"); return; }
        if (dir < 0 || dir > 8) { reply("ERR dir"); return; }
        applyHat(idx, (signed char)dir);
        sendRpt();
        reply("OK");
        return;
    }

    if (c == "FEATURE?")
    {
#if !HIL_FEATURE_REPORT_LEN
        reply("ERR disabled");
        return;
#else
        printBytesHex("FEATURE", bleGamepad.isFeatureReceived(),
                      bleGamepad.getFeatureBuffer(), HIL_FEATURE_REPORT_LEN);
        return;
#endif
    }

    if (c == "FEATURE")   // FEATURE SET <hex>
    {
#if !HIL_FEATURE_REPORT_LEN
        reply("ERR disabled");
        return;
#else
        if (n < 3 || t[1] != "SET") { reply("ERR args"); return; }
        uint8_t buf[HIL_FEATURE_REPORT_LEN];
        int got = hexToBytes(t[2], buf, HIL_FEATURE_REPORT_LEN);
        if (got < 0) { reply("ERR hex"); return; }
        bleGamepad.setFeatureBuffer(buf, got);
        reply("OK");
        return;
#endif
    }

    if (c == "OUTPUT?")
    {
#if !HIL_OUTPUT_REPORT_LEN
        reply("ERR disabled");
        return;
#else
        printBytesHex("OUTPUT", bleGamepad.isOutputReceived(),
                      bleGamepad.getOutputBuffer(), HIL_OUTPUT_REPORT_LEN);
        return;
#endif
    }

    if (c == "BATTERY")
    {
        if (n < 2) { reply("ERR args"); return; }
        if (t[1] == "SWEEP" || t[1] == "SWEEP?")
        {
#if defined(HIL_BATTERY_SWEEP_MS) && HIL_BATTERY_SWEEP_MS > 0
            if (t[1] == "SWEEP") sweepOn = true;
            Serial.printf("SWEEP %d %d\n", sweepOn ? 1 : 0, (int)HIL_BATTERY_SWEEP_MS);
#else
            reply(t[1] == "SWEEP" ? "ERR disabled" : "SWEEP 0 0");
#endif
            return;
        }
        int lvl = t[1].toInt();
        if (lvl < 0 || lvl > 100) { reply("ERR range"); return; }
#if defined(HIL_BATTERY_SWEEP_MS) && HIL_BATTERY_SWEEP_MS > 0
        sweepOn = false;
#endif
        bleGamepad.setBatteryLevel(lvl);
#if HIL_SINPUT
        // SInput carries the level in its input report. The library sends one on a
        // change when autoReport is on; this build runs with it off, so send it here.
        sendRpt();
#endif
        reply("OK");
        return;
    }

    if (c == "POWERSTATE")
    {
        // POWERSTATE <info> <discharging> <charging> <level> -- raw bytes for
        // setPowerStateAll(); host reads them back from the 0x2A1A Battery
        // Power State characteristic. See BleGamepad.h::setPowerStateAll and
        // the BLE Battery Power State bitfield.
        if (n < 5) { reply("ERR args"); return; }
        long v[4];
        for (int i = 0; i < 4; i++)
        {
            v[i] = t[i + 1].toInt();
            if (v[i] < 0 || v[i] > 255) { reply("ERR range"); return; }
        }
        bleGamepad.setPowerStateAll((uint8_t)v[0], (uint8_t)v[1],
                                    (uint8_t)v[2], (uint8_t)v[3]);
#if HIL_SINPUT
        sendRpt(); // the plug status rides in the SInput input report, as BATTERY above
#endif
        reply("OK");
        return;
    }

    if (c == "HEARTBEAT" || c == "HEARTBEAT?")
    {
        // HEARTBEAT <ms> | HEARTBEAT? -- the library's SInput heartbeat: it resends
        // the input report after <ms> without one, so battery and power state
        // reach the host while nothing moves (default 60000, 0 = off). Tests
        // shorten it rather than wait a minute.
#if !HIL_SINPUT
        reply("ERR disabled");
#elif !defined(BLE_GAMEPAD_HAS_SINPUT_HEARTBEAT)
        reply("ERR unsupported");
#else
        if (c == "HEARTBEAT")
        {
            if (n < 2) { reply("ERR args"); return; }
            long ms = t[1].toInt();
            if (ms < 0 || (ms == 0 && t[1] != "0")) { reply("ERR range"); return; }
            heartbeatMs = (uint32_t)ms;
            bleGamepad.setSInputHeartbeatMs(heartbeatMs);
        }
        Serial.printf("HEARTBEAT %lu\n", (unsigned long)heartbeatMs);
#endif
        return;
    }

    // SInput-only commands. Report what the host sent (rumble, RGB, player LED)
    // and drive the report fields the generic profiles don't have (IMU, touch).
    if (c == "MOTION" || c == "TOUCH" || c == "RUMBLE?" || c == "RGB?" || c == "PLED?")
    {
#if !HIL_SINPUT
        reply("ERR disabled");
        return;
#else
        if (c == "MOTION")   // MOTION <gx> <gy> <gz> <ax> <ay> <az>, raw int16 counts
        {
            if (n < 7) { reply("ERR args"); return; }
            long v[6];
            for (int i = 0; i < 6; i++)
            {
                v[i] = t[i + 1].toInt();
                if (v[i] < -32768 || v[i] > 32767) { reply("ERR range"); return; }
            }
            bleGamepad.setMotionControls(v[0], v[1], v[2], v[3], v[4], v[5]);
            sendRpt();
            reply("OK");
            return;
        }
        if (c == "TOUCH")    // TOUCH <finger 0|1> <x> <y> <pressure>, pressure 0 = lifted
        {
            if (n < 5) { reply("ERR args"); return; }
            long f = t[1].toInt(), x = t[2].toInt(), y = t[3].toInt(), p = t[4].toInt();
            if (f < 0 || f > 1 || x < -32768 || x > 32767 || y < -32768 || y > 32767 || p < 0 || p > 65535)
            {
                reply("ERR range");
                return;
            }
            bleGamepad.setTouchpad((uint8_t)f, (int16_t)x, (int16_t)y, (uint16_t)p);
            sendRpt();
            reply("OK");
            return;
        }
        // The *Received() getters clear their flag, so recv=1 means "new since the last query".
        if (c == "RUMBLE?")
        {
            bool recv = bleGamepad.isRumbleReceived();
            Serial.printf("RUMBLE recv=%d left=%u right=%u\n", recv ? 1 : 0,
                          bleGamepad.getRumbleLeftAmplitude(), bleGamepad.getRumbleRightAmplitude());
            return;
        }
        if (c == "RGB?")
        {
            bool recv = bleGamepad.isRgbReceived();
            Serial.printf("RGB recv=%d r=%u g=%u b=%u\n", recv ? 1 : 0,
                          bleGamepad.getRgbRed(), bleGamepad.getRgbGreen(), bleGamepad.getRgbBlue());
            return;
        }
        // PLED?
        bool recv = bleGamepad.isPlayerLedReceived();
        Serial.printf("PLED recv=%d %u\n", recv ? 1 : 0, bleGamepad.getPlayerLedIndex());
        return;
#endif
    }

    if (c == "SIM")   // SIM <rudder|throttle|accelerator|brake|steering> <int16>
    {
        if (n < 3) { reply("ERR args"); return; }
        int idx = -1;
        for (int i = 0; i < 5; i++)
            if (t[1].equalsIgnoreCase(HIL_SIM_TOKENS[i])) idx = i;
        if (idx < 0) { reply("ERR control"); return; }
        if (!HIL_SIM_ON[idx]) { reply("ERR disabled"); return; }
        long v = t[2].toInt();
        if (v < -32768 || v > 32767) { reply("ERR range"); return; }
        applySim(idx, (int16_t)v);
        sendRpt();
        reply("OK");
        return;
    }

    if (c == "RESET")
    {
        bleGamepad.resetButtons();
#if HIL_SPECIALS
        for (int i = 0; i < 8; i++) bleGamepad.releaseSpecialButton(i);
#endif
        for (int i = 0; i < 8; i++) applyAxis(i, 0);
        for (int i = 1; i <= HIL_HAT_COUNT; i++) applyHat(i, 0);
        for (int i = 0; i < 5; i++)
            if (HIL_SIM_ON[i]) applySim(i, 0);
#if HIL_SINPUT
        bleGamepad.setMotionControls(0, 0, 0, 0, 0, 0);
        bleGamepad.setTouchpad(0, 0, 0, 0);
        bleGamepad.setTouchpad(1, 0, 0, 0);
#if defined(BLE_GAMEPAD_HAS_SINPUT_HEARTBEAT)
        // A test's HEARTBEAT must not outlive it: the next run starts from the default.
        heartbeatMs = BLE_GAMEPAD_SINPUT_HEARTBEAT_MS;
        bleGamepad.setSInputHeartbeatMs(heartbeatMs);
#endif
#endif
        sendRpt();
        reply("OK");
        return;
    }

    reply("ERR unknown");
}

void setup()
{
    Serial.begin(115200);
#if HIL_USB_CONSOLE
    usbTxRoom = Serial.availableForWrite();
#endif
    line.reserve(64);
    ledLoad();
    ledSetup();
    connLedSetup();
    identityLoad();
    padName = storedName.length() ? std::string(storedName.c_str()) : builtInName();
    new (bleGamepadStorage) HilGamepad(padName, HIL_DIS_MANUFACTURER);
    allowPending = allowList.length() > 0;
    hilApplyProfile(bleGamepadConfig);
    // begin() is called here, from setup(), exactly like the TestAll example.
    // Calling it later from loop() in response to a serial command reliably
    // wedged the NimBLE server task on the classic ESP32 (advertising never
    // started, board reset-looped) -- so the firmware always advertises once
    // booted, and BEGIN is just a handshake. Both boards carry distinct names
    // ("HILpad esp32dev" / "HILpad esp32c3") so the harness still bonds the
    // right one.
    bleGamepad.begin(&bleGamepadConfig);
    Serial.println("HIL hil_runner ready profile=" HIL_PROFILE_NAME " board=" HIL_BOARD_NAME);
}

void loop()
{
    // Commands sent before Bluetooth is up wait in the serial buffer (see bleStarted).
    while ((bleStarted || millis() >= BLE_START_WAIT_MS) && Serial.available())
    {
        char ch = (char)Serial.read();
        if (ch == '\r') continue;
        if (ch == '\n')
        {
            line.trim();
            if (line.length()) handle(line);
            line = "";
        }
        else if (line.length() < 120)
        {
            line += ch;
        }
    }
    ledService();
    connLedService();
    batterySweepService();
    linkWatchStart();
    allowApply();
    advRescue();
    advRefresh();
    banCheck();
#if HIL_USB_CONSOLE
    usbConsoleNudge();
#endif
}
