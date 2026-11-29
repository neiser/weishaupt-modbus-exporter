# weishaupt-modbus-exporter

Prometheus exporter for Weishaupt WWP heat pumps (WWP-CPU-COM controller) via Modbus TCP.
Optionally it also reads the "Fachmann" (expert) values from the WEM portal.
It is a single Python 3 script that uses only the standard library.

The metric names keep the `wemportal_` prefix of the former WEM portal scraper, so existing
dashboards and alerts keep working.

## Usage

```
weishaupt-modbus-exporter --host <heat pump> [--port 502] [--unit 1] [--listen 0.0.0.0:9808]
    [--heater1-watts 3500]
    [--wemportal [--wemportal-interval 300] [--wemportal-credentials-dir <dir>]]
```

`--heater1-watts` is the electrical power of electric heater E1, see
[Estimated electrical power](#estimated-electrical-power). The `--wemportal` options are
described in [WEM portal](#wem-portal).

Every scrape of `http://<listen>/metrics` reads all registers once. If the heat pump cannot
be reached, the response only contains `wemportal_up 0`; otherwise `wemportal_up 1`.
Registers that report one of the "no value" markers (-32768, -32767, ...) are left out.

## Metrics

Unless noted otherwise, the registers come from the Weishaupt "Datenpunktliste Modbus TCP (WWP)",
document number 83807301. Input registers are read with function code 4, holding registers with
function code 3.

| Metric (`wemportal_` prefix) | Type | Register | Meaning |
|---|---|---|---|
| `current_outside_temperature_celsius` | gauge | 30001 | Outside temperature |
| `error_code` | gauge | 30003 | Active error code, 65535 = none |
| `warning_code` | gauge | 30004 | Active warning code, 65535 = none |
| `system_state`, `system_state_info{value}` | gauge | 30006 | System operating state |
| `room_set_temperature_celsius` | gauge | 31101 | Room set temperature, heating circuit 1 |
| `water_inlet_set_temperature_celsius` | gauge | 31104 | Flow set temperature, heating circuit 1 |
| `hot_water_set_temperature_celsius` | gauge | 32101 | Hot water set temperature |
| `hot_water_temperature_celsius` | gauge | 32102 | Hot water temperature |
| `operating_state`, `operating_state_info{value}` | gauge | 33101 | Heat pump operating state |
| `fault_free` | gauge | 33102 | 1 = no fault, 0 = fault active |
| `performance_request_ratio` | gauge | 33103 | Requested power in percent |
| `lwt_temperature_celsius` | gauge | 33104 | Flow temperature of the heat pump, portal value "LWT" |
| `water_outlet_temperature_celsius` | gauge | 33105 | Return temperature |
| `inside_heat_exchanger_temperature_celsius` | gauge | 33107 | Inside heat exchanger temperature, undocumented |
| `water_inlet_temperature_celsius` | gauge | 33111 | Common flow temperature (B7), portal value "Heizkreis Vorlauftemperatur" |
| `wez2_state` | gauge | 34101 | State of the second heat generator |
| `heating1_cycles_total` | counter | 34102 | Switching cycles of electric heater 1 |
| `heating1_state` | gauge | 34104 | State of electric heater 1 |
| `heating2_state` | gauge | 34105 | State of electric heater 2 |
| `sg_ready1_state`, `sg_ready2_state` | gauge | 35101, 35102 | SG Ready inputs |
| `total_energy_per_day`, `_yesterday` | gauge | 36101, 36102 | Thermal energy, total, in kWh |
| `heating_energy_per_day`, `_yesterday` | gauge | 36201, 36202 | Thermal energy for heating in kWh |
| `water_energy_per_day`, `_yesterday` | gauge | 36301, 36302 | Thermal energy for hot water in kWh |
| `cooling_energy_per_day` | gauge | 36401 | Thermal energy for cooling in kWh |
| `electrical_energy_per_day`, `_yesterday` | gauge | 36701, 36702 | Electrical energy in kWh, undocumented |
| `system_operating_mode`, `system_operating_mode_info{value}` | gauge | 40001 (holding) | System operating mode |
| `pv_power_setpoint_watts` | gauge | 40002 (holding) | PV power setpoint, for example written by evcc |
| `room_comfort_set_temperature_celsius`, `room_normal_…`, `room_setback_…` | gauge | 41105-41107 (holding) | Room set temperatures comfort, normal and setback, heating circuit 1 |
| `heating_curve_ratio` | gauge | 41108 (holding) | Heating curve of heating circuit 1, undocumented |
| `hot_water_normal_set_temperature_celsius`, `hot_water_setback_…` | gauge | 42103, 42104 (holding) | Hot water set temperatures normal and setback |
| `up` | gauge | | 1 if the last scrape reached the heat pump |

Notes on the register sources:

- The names of the flow temperatures follow the portal and the former scraper: 33104
  matches the portal value "LWT" (`lwt_temperature_celsius`), 33111 matches "Heizkreis
  Vorlauftemperatur" (`water_inlet_temperature_celsius`, the actual value to
  `water_inlet_set_temperature_celsius`). The two differ while heater E1 runs, because B7
  sits behind it.
- 33107 is not part of 83807301. Its value matches the portal value "Wärmetauscher Innen".
- 34102 is listed in 83807301 as "Betriebsstunden 2ter WEZ" (operating hours of the second
  heat generator). Its value matches the portal value "Schaltspiele E1" (switching cycles of
  electric heater 1), so it is exported as a counter with that meaning.
- 36701-36704 (electrical energy) are not part of 83807301. They are known from the
  Home Assistant community.
- 41108 is not part of 83807301. Its value (60) matches the heating curve 0.60 set on
  the device.

## What the heat pump offers over Modbus

A read-only scan of all addresses (function codes 3 and 4) on firmware WWP-CPU T5.3 found:

- Only 30001-39998 (input) and 40001-49998 (holding) answer. Every read that starts
  elsewhere gets exception 2.
- 141 data points carry values; every other address reads 0xFFFF. A block read that
  includes such an address answers with the exception bit set but still sends the
  data, so a standard Modbus client drops the whole block. The exporter reads one
  register per request for this reason.
- A read of 125 registers hangs the connection until the timeout; 120 work.
- The data points are those of 83807301 plus a few undocumented ones (33107, 34102,
  34103, 36701-36704, 36801, 41108-41112). The WEM portal shows more values than
  Modbus offers: refrigerant, outdoor heat exchanger, hot gas and air inlet temperatures,
  compressor frequency, operating hours and cycles, defrost cycles, switch-over
  valve, live volume flow and electrical power are not available in any register,
  neither as 16 nor as 32 bit.
- The energy statistics count whole kWh. The day registers (36101, 36201, 36301,
  36701) count up during the day and reset to 0 at local midnight; the "yesterday"
  registers (36102, 36202, 36302, 36702) hold the previous day's value. The month and
  year registers, all cooling registers (364xx) and 36801 read 0, while the portal
  shows month and year values. The exporter leaves out the month and year registers and
  the cooling registers except 36401.
- The Modbus setting "Zugriff" has the values Aus, Ein and Service. Service allows
  access for 60 minutes only (manual 83315301); it does not add registers.

The `*_info` metrics carry the decoded state name in the `value` label, for example
`wemportal_operating_state_info{value="HEIZBETRIEB"} 1`.

## Estimated electrical power

No register reports the electrical power, so `wemportal_heatpump_estimated_power_watts`
estimates it from the load request (33103), outside temperature (30001), flow temperature
(33104) and operating state (33101):

- Load request 0 %: 12 W standby.
- Otherwise, with r = load request in % and lift = flow − outside temperature in K:
  `408.4 + 9.0·r + 0.4·r·lift − 5.51·lift`, plus `828.04 − 12.67·r` during hot water
  or legionella protection, and at least 150 W.
- While electric heater E1 is on (`heating1_state`, 34104), add `--heater1-watts`. The
  default of 3500 W is the controller setting "Effizienz" of E1.

The coefficients are a linear fit of 1-minute values from 2022-05 to 2024-01, when an
electricity meter measured the heat pump of a WWP LS 8-B R-E. On data from 2023-10 to 2024-01,
which the fit did not see, the mean absolute error is 107 W for 1-minute values, 92 W for
15-minute averages and 1.3 kWh per day at 9.7 kWh per day on average. A model that also used
the compressor frequency from the WEM portal was not more accurate. Electric heater E2 and
defrosting are not part of the estimate. The coefficients apply to this installation only.

## WEM portal

With `--wemportal`, a background thread logs in to the web page of the WEM portal
(`https://www.wemportal.com/Web/`) and reads the table of the "Fachmann" tab. Scrapes only
read the values of the last poll and never send requests to the portal. If the portal fails,
the Modbus metrics keep working.

Each poll switches to the Fachmann tab, which makes the portal fetch fresh values from the
heat pump. The page of the tab switch still shows the values of the previous refresh. After
10 seconds, and then every 5 seconds, the exporter sends the page's own timer postback until
the refresh is done: the refresh button has lost the class `rbDisabled` and the timer
`timerUpdateData` is no longer enabled. If that takes more than 60 seconds, the poll fails.
A poll costs 2 requests for the tab switch plus one per timer postback, usually 4 or 5 in
total. The exporter sends no other postbacks, so it cannot change settings.

A finished refresh is published only if it is fresh: the outside temperature, LWT
(against 33104) and Schaltspiele E1 must match the
Modbus values of the last scrape (within 1 K, 3 K and 1),
and while the compressor runs the values must differ from the previous poll. Otherwise the
poll counts in `web_refresh_failures_total`, and the last good values and their timestamp
stay.

The exporter keeps one session. When the portal answers with its login page, an error page
(for example a viewstate error), an unknown page or a page without the table, it logs in
again (3 requests) and repeats the poll once.

The portal blocks clients that send too many requests. On HTTP 403 or 429 the exporter stops
and waits 30 minutes, doubling up to 6 hours. After other errors it waits one interval,
doubling up to 1 hour. Portal values older than 3 intervals are left out.

| Option | Default | Meaning |
|---|---|---|
| `--wemportal` | off | Enable the portal source |
| `--wemportal-interval` | 300 | Seconds between two polls, at least 60 |
| `--wemportal-credentials-dir` | `$CREDENTIALS_DIRECTORY` | Directory with the files `wemportal-username` and `wemportal-password` |

The credential files are read as they are; only a trailing newline is removed.

Values that Modbus reports as well (temperatures, load request, states, Schaltspiele E1)
are left out. Of the statistics only month and year are exported, because Modbus reads 0
for them; the day values come from Modbus. Most names are those of the former portal
scraper.

| Metric (`wemportal_` prefix) | Type | Unit | Portal value |
|---|---|---|---|
| `average_outside_temperature_celsius` | gauge | °C | AT Mittelwert |
| `longtime_outside_temperature_celsius` | gauge | °C | AT Langzeitwert |
| `heatpump_set_temperature_celsius` | gauge | °C | Wärmepumpe Solltemperatur |
| `dynamic_switch_temperature_difference_kelvin` | gauge | K | Schaltdifferenz dynamisch |
| `pump_rotation_ratio` | gauge | % | Drehzahl Pumpe M1 |
| `volume_flow_cubicmeter_per_hour` | gauge | m³/h | Volumenstrom |
| `set_frequency_compressor_hertz` | gauge | Hz | Soll Frequenz Verdichter, 0 when "Aus" |
| `frequency_compressor_hertz` | gauge | Hz | Ist Frequenz Verdichter, 0 when "Aus" |
| `air_inlet_temperature_celsius` | gauge | °C | Luftansaugtemperatur |
| `outside_heat_exchanger_inlet_temperature_celsius` | gauge | °C | Wärmetauscher AG Eintritt |
| `outside_heat_exchanger_middle_temperature_celsius` | gauge | °C | Wärmetauscher AG Mitte |
| `pressure_gas_temperature_celsius` | gauge | °C | Druckgas (hot gas) |
| `refrigerant_inside_temperature_celsius` | gauge | °C | Kältemittel Innen |
| `compressor_operating_hours` | counter | h | Betriebsstd. Verdichter |
| `compressor_cycles_total` | counter | | Schaltspiele Verdichter |
| `defrosting_cycles_total` | counter | | Schaltspiele Abtauen |
| `heating1_operating_hours`, `heating2_operating_hours` | counter | h | Betriebsstunden E1, E2 |
| `heating2_cycles_total` | counter | | Schaltspiele E2 |
| `{heating,water,total,electrical}_energy_per_month` | gauge | kWh | th. Energie Heizen, WW, gesamt and elektrische Energie, Monat (3 decimals) |
| `{heating,water,total,electrical}_energy_per_year` | gauge | kWh | the same for Jahr |
| `crossover_valve_setting_info{value}` | gauge | | Stellung Umschaltventil, for example `Heizkreis` or `Warmwasser` |
| `device_info{wwp_sg,wwp_cpu,outdoor_unit}` | gauge | | Version WWP-SG, Version WWP-CPU, Außengerät Variante |
| `web_up` | gauge | | 1 if the last poll got fresh values |
| `web_last_success_timestamp_seconds` | gauge | s | Time of the last poll with confirmed fresh values |
| `web_blocked` | gauge | | 1 while backing off after HTTP 403 or 429 |
| `web_requests_total` | counter | | HTTP requests sent to the portal, redirects included |
| `web_poll_requests` | gauge | | HTTP requests of the last poll |
| `web_logins_total` | counter | | Logins |
| `web_refresh_failures_total` | counter | | Polls whose refresh did not finish within 60 s or gave old values |
| `web_refresh_seconds` | gauge | s | Time from the tab switch to the finished refresh in the last successful poll |

The login, the form fields of the tab switch and the table layout come from
[hass-WEM-Portal](https://github.com/erikkastelec/hass-WEM-Portal) (MIT, Copyright (c) 2021
Erik Kastelec). The tests in `tests/` use saved, anonymized Fachmann pages during and after a refresh, and
small login and error pages.

## NixOS

Add the flake as an input and import the module:

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    weishaupt-modbus-exporter.url = "github:neiser/weishaupt-modbus-exporter";
    weishaupt-modbus-exporter.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = { nixpkgs, weishaupt-modbus-exporter, ... }: {
    nixosConfigurations.home-server = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [
        weishaupt-modbus-exporter.nixosModules.default
        {
          services.weishaupt-modbus-exporter = {
            enable = true;
            host = "wwp-cpu-com.grub.internal";
            # port = 502; unit = 1; listen = "127.0.0.1:9808"; extraArgs = [ ];
            wemportal = {
              enable = true;
              interval = 300;
              usernameFile = "/run/secrets/wemportal/username";
              passwordFile = "/run/secrets/wemportal/password";
            };
          };
        }
      ];
    };
  };
}
```

The service runs with `DynamicUser` and restarts automatically. The module passes the two
portal files to it as the systemd credentials `wemportal-username` and `wemportal-password`. The flake also provides
`packages.x86_64-linux.default` and `overlays.default`, which adds `pkgs.weishaupt-modbus-exporter`.

## License

MIT, see [LICENSE](LICENSE).
