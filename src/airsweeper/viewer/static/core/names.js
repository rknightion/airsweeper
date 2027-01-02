// Display vocabulary only. Keep the stored spelling in links, searches and downloads.
const systems = {
  __proto__: null,
  dmr: "DMR", dpmr: "dPMR", edacs: "EDACS", idas: "NXDN iDAS", mpt: "MPT 1327",
  nxdn: "NXDN", nxdn48: "NXDN 48", nxdn96: "NXDN 96", p25: "P25", smartnet: "SmartNet",
  p25p1: "P25 phase 1", p25p2: "P25 phase 2", tetra: "TETRA", ysf: "Yaesu System Fusion",
};
const kinds = {
  __proto__: null,
  "802.15.4-short": "IEEE 802.15.4 short address", aprs: "APRS call sign",
  avlc: "AVLC address",
  "beacon-406": "406 MHz beacon", "beacon-406-sgb": "Second generation 406 MHz beacon",
  bidcos: "BidCoS device", "ble-addr": "Bluetooth LE advertiser",
  callsign: "Call sign", channel: "Channel", "dab-eid": "DAB ensemble identifier",
  "dect-rfpi": "DECT fixed part (RFPI)",
  dgps: "DGPS station",
  enocean: "EnOcean device", eui64: "EUI-64 address",
  fleetsync: "FleetSync unit", flex: "FLEX pager", flight: "Flight identifier",
  "ground-station": "Ground station",
  "gsm-cell": "GSM cell", "hfdl-ac": "HFDL aircraft", "hfdl-gs": "HFDL ground station",
  icao24: "Aircraft address (ICAO)",
  "idas-site": "NXDN iDAS site", ip: "IP address",
  "knx-group": "KNX group address", "knx-individual": "KNX individual address",
  "knx-serial-or-domain": "KNX serial number or domain", "lj1200-address": "LJ-1200 address",
  "inmarsat-les": "Inmarsat land earth station",
  "inmarsat-mes": "Inmarsat messaging",
  "lj1200-site": "LJ-1200 site", lorawan: "LoRaWAN device", "lorawan-netid": "LoRaWAN network",
  "lte-cell": "LTE cell", "nr-cell": "NR cell",
  mac: "MAC address", "mains-energy": "Mains energy device",
  mdc1200: "MDC1200 unit", meshcore: "MeshCore node", meshtastic: "Meshtastic node", mmsi: "Maritime identity (MMSI)",
  "nav-ident": "Navigation beacon", navtex: "NAVTEX station",
  "p25-system": "P25 system", pocsag: "POCSAG pager", ermes: "ERMES pager",
  ramses2: "RAMSES II device",
  "rds-pi": "RDS programme identity", registration: "Aircraft registration",
  sigfox: "Sigfox device", "smartnet-system": "SmartNet system", sonde: "Weather balloon",
  "tetra-network": "TETRA network",
  "tetra-ssi": "TETRA short subscriber identity", "tetra-tsi": "TETRA subscriber identity",
  "uat-1": "UAT self-assigned address", "uat-3": "UAT TIS-B track",
  "uat-4": "UAT surface vehicle", "uat-5": "UAT fixed beacon",
  wize: "Wize meter", wmbus: "Wireless M-Bus meter", zwave: "Z-Wave device",
  sensor: "Sensor", example: "Example identity", "example-sensor": "Example sensor", "example-radio": "Example radio",
};
const roles = {
  __proto__: null,
  sender: "sender", receiver: "recipient", group: "talkgroup", device: "device", network: "network",
  source: "source", destination: "destination", site: "site", heard: "heard station", relay: "relay",
  originator: "originating station", reflector: "reflector",
  address: "address", recipient: "recipient", target: "target",
  "join-server": "join server", "address-0": "first address", "address-1": "second address", "address-2": "third address",
  repeater1: "first repeater", repeater2: "second repeater", uplink: "uplink", downlink: "downlink",
  destination_id: "destination radio", source_id: "source radio", downlink_id: "downlink radio",
  uplink_id: "uplink radio", relay_id: "relay radio", radio_id: "radio",
};
const statuses = {
  __proto__: null,
  audio: "Decoded", "encrypted-skip": "Encrypted, not decoded", failed: "Decoding failed",
  ok: "Decoded", encrypted: "Encrypted", "no audio": "No sound",
};

// New decoders must not break an older page. Browser checks flag the omission without logging data.
function missing(kind) {
  console.warn(`Missing readable name: ${kind}`);
  return `Unknown ${kind}`;
}

export function schemeName(scheme) {
  if (kinds[scheme]) return kinds[scheme];
  if (scheme.startsWith("rtl433/")) return `Sensor (${scheme.slice(7)})`;
  const radio = /^(.+)-(group|radio)$/.exec(scheme);
  if (radio && systems[radio[1]]) return `${systems[radio[1]]} ${radio[2] === "group" ? "talkgroup" : "radio"}`;
  return missing("identity kind");
}

/** The short name for a radio or talkgroup where the heading already gives its kind. */
export function systemName(scheme) {
  return systems[scheme.replace(/-(radio|group)$/, "")] || schemeName(scheme);
}

/** A protocol's display name for player and call metadata, without warning on unknown names. */
export function protocolName(protocol) {
  const key = String(protocol || "").toLowerCase();
  if (!key) return "";
  return systems[key] || kinds[`${key}-radio`] || kinds[key] || protocol;
}

/** Receiver means our own radio elsewhere in the viewer. */
export function roleName(role, scheme) {
  if (role === "receiver" && ["pocsag", "flex"].includes(scheme)) return "pager";
  if (role === "group" && scheme === "knx-group") return "group";
  return roles[role] || missing("role");
}

export const roleHeading = (role, scheme) => roleName(role, scheme).replace(/^./, (first) => first.toUpperCase());
export const statusName = (value) => statuses[value] || missing("call status");
