#!/usr/bin/env python3
"""Prometheus exporter for Weishaupt WWP heat pumps via Modbus TCP, optionally with the WEM portal.

Metric names follow the former WEM portal scraper (wemportal_*) where the meaning is the same.
Register list: Weishaupt Datenpunktliste Modbus TCP (WWP), 83807301.
"""
import argparse
import html.parser
import http.cookiejar
import os
import re
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NO_VALUE = {-32768, -32767, -32766, -32758, -32757}

STATES = (
    'UNDEFINIERT RELAISTEST NOTAUS DIAGNOSE HANDBETRIEB HANDBETRIEB_HEIZEN HANDBETRIEB_KUEHLEN '
    'MANUELLER_ABTAUBETRIEB ABTAUEN WEZ2 EVU_SPERRE SG_TARIF SG_MAXIMAL TARIFLADUNG ERHOEHTER_BETRIEB '
    'STANDZEIT STANDBYBETRIEB SPUELBETRIEB FROSTSCHUTZ HEIZBETRIEB WARMWASSERBETRIEB LEGIONELLENSCHUTZ '
    'UMSCHALTUNG_HZ_KU KUEHLBETRIEB PASSIVE_KUEHLUNG SOMMERBETRIEB SCHWIMMBAD URLAUB ESTRICHT GESPERRT '
    'SPERRE_AT SPERRE_SOMMER SPERRE_WINTER EINSATZGRENZE HK_SPERRE BEREITSCHAFT REGENERATIV SGR3_HEIZEN '
    'SGR3_KUEHLEN SGR3_WARMWASSER SGR4_HEIZEN SGR4_KUEHLEN SGR4_WARMWASSER OELRUECKFUEHRUNG'
).split()
SYSTEM_MODES = {1: 'HEIZEN', 2: 'KUEHLEN', 3: 'SOMMER', 4: 'STANDBY', 5: '2.WEZ'}

INPUT, HOLDING = 4, 3

# (metric, type, function code, register, scale, help)
REGISTERS = [
    ('current_outside_temperature_celsius', 'gauge', INPUT, 30001, 0.1, 'Außentemperatur'),
    ('error_code', 'gauge', INPUT, 30003, 1, 'Aktiver Fehlercode, 65535 = keiner'),
    ('warning_code', 'gauge', INPUT, 30004, 1, 'Aktiver Warncode, 65535 = keiner'),
    ('room_set_temperature_celsius', 'gauge', INPUT, 31101, 0.1, 'Raumsolltemperatur Heizkreis 1'),
    ('water_inlet_set_temperature_celsius', 'gauge', INPUT, 31104, 0.1, 'Vorlaufsolltemperatur Heizkreis 1'),
    ('hot_water_set_temperature_celsius', 'gauge', INPUT, 32101, 0.1, 'Warmwassersolltemperatur'),
    ('hot_water_temperature_celsius', 'gauge', INPUT, 32102, 0.1, 'Warmwassertemperatur'),
    ('fault_free', 'gauge', INPUT, 33102, 1, '1 = störungsfreier Betrieb, 0 = Fehler aktiv'),
    ('performance_request_ratio', 'gauge', INPUT, 33103, 1, 'Leistungsanforderung in %'),
    ('water_inlet_temperature_celsius', 'gauge', INPUT, 33104, 0.1, 'Vorlauftemperatur'),
    ('water_outlet_temperature_celsius', 'gauge', INPUT, 33105, 0.1, 'Rücklauftemperatur'),
    # 33107 is not in 83807301; it usually matches the portal value "LWT" (B4), see README.
    ('lwt_temperature_celsius', 'gauge', INPUT, 33107, 0.1, 'Vorlauftemperatur LWT (B4)'),
    ('sum_flow_temperature_celsius', 'gauge', INPUT, 33111, 0.1, 'Summenvorlauf (B7)'),
    ('wez2_state', 'gauge', INPUT, 34101, 1, 'Status 2. WEZ'),
    # 83807301 calls 34102 "Betriebsstunden 2ter WEZ"; its value matches the portal value "Schaltspiele E1".
    ('heating1_cycles_total', 'counter', INPUT, 34102, 1, 'Schaltspiele E-Heizung 1'),
    ('heating1_state', 'gauge', INPUT, 34104, 1, 'Status E-Heizung 1'),
    ('heating2_state', 'gauge', INPUT, 34105, 1, 'Status E-Heizung 2'),
    ('sg_ready1_state', 'gauge', INPUT, 35101, 1, 'Eingang SG Ready 1'),
    ('sg_ready2_state', 'gauge', INPUT, 35102, 1, 'Eingang SG Ready 2'),
    ('total_energy_per_day', 'gauge', INPUT, 36101, 1, 'Thermische Energie gesamt heute in kWh'),
    ('total_energy_yesterday', 'gauge', INPUT, 36102, 1, 'Thermische Energie gesamt gestern in kWh'),
    ('total_energy_per_month', 'gauge', INPUT, 36103, 1, 'Thermische Energie gesamt Monat in kWh'),
    ('total_energy_per_year', 'gauge', INPUT, 36104, 1, 'Thermische Energie gesamt Jahr in kWh'),
    ('heating_energy_per_day', 'gauge', INPUT, 36201, 1, 'Thermische Energie Heizen heute in kWh'),
    ('heating_energy_yesterday', 'gauge', INPUT, 36202, 1, 'Thermische Energie Heizen gestern in kWh'),
    ('heating_energy_per_month', 'gauge', INPUT, 36203, 1, 'Thermische Energie Heizen Monat in kWh'),
    ('heating_energy_per_year', 'gauge', INPUT, 36204, 1, 'Thermische Energie Heizen Jahr in kWh'),
    ('water_energy_per_day', 'gauge', INPUT, 36301, 1, 'Thermische Energie Warmwasser heute in kWh'),
    ('water_energy_yesterday', 'gauge', INPUT, 36302, 1, 'Thermische Energie Warmwasser gestern in kWh'),
    ('water_energy_per_month', 'gauge', INPUT, 36303, 1, 'Thermische Energie Warmwasser Monat in kWh'),
    ('water_energy_per_year', 'gauge', INPUT, 36304, 1, 'Thermische Energie Warmwasser Jahr in kWh'),
    ('cooling_energy_per_day', 'gauge', INPUT, 36401, 1, 'Thermische Energie Kühlen heute in kWh'),
    ('cooling_energy_per_month', 'gauge', INPUT, 36403, 1, 'Thermische Energie Kühlen Monat in kWh'),
    ('cooling_energy_per_year', 'gauge', INPUT, 36404, 1, 'Thermische Energie Kühlen Jahr in kWh'),
    # 367xx is not in 83807301; known from the Home Assistant community.
    ('electrical_energy_per_day', 'gauge', INPUT, 36701, 1, 'Elektrische Energie heute in kWh'),
    ('electrical_energy_yesterday', 'gauge', INPUT, 36702, 1, 'Elektrische Energie gestern in kWh'),
    ('electrical_energy_per_month', 'gauge', INPUT, 36703, 1, 'Elektrische Energie Monat in kWh'),
    ('electrical_energy_per_year', 'gauge', INPUT, 36704, 1, 'Elektrische Energie Jahr in kWh'),
    ('pv_power_setpoint_watts', 'gauge', HOLDING, 40002, 1, 'SollwertPV (Leistungsvorgabe, z. B. von evcc)'),
    ('room_comfort_set_temperature_celsius', 'gauge', HOLDING, 41105, 0.1, 'Raumsolltemperatur Komfort Heizkreis 1'),
    ('room_normal_set_temperature_celsius', 'gauge', HOLDING, 41106, 0.1, 'Raumsolltemperatur Normal Heizkreis 1'),
    ('room_setback_set_temperature_celsius', 'gauge', HOLDING, 41107, 0.1, 'Raumsolltemperatur Absenk Heizkreis 1'),
    # 41108 is not in 83807301; it matches the heating curve set on the device.
    ('heating_curve_ratio', 'gauge', HOLDING, 41108, 0.01, 'Heizkurve Heizkreis 1'),
    ('hot_water_normal_set_temperature_celsius', 'gauge', HOLDING, 42103, 0.1, 'Warmwassersolltemperatur Normal'),
    ('hot_water_setback_set_temperature_celsius', 'gauge', HOLDING, 42104, 0.1, 'Warmwassersolltemperatur Absenk'),
]
STATE_REGISTERS = [
    ('system_state', INPUT, 30006, STATES, 'Betriebsstatusanzeige System'),
    ('operating_state', INPUT, 33101, STATES, 'Betrieb Wärmepumpe'),
    ('system_operating_mode', HOLDING, 40001, SYSTEM_MODES, 'Systembetriebsart'),
]


class ModbusClient:
    def __init__(self, host, port, unit):
        self.address = (host, port)
        self.unit = unit
        self.sock = None
        self.tid = 0

    def read(self, fc, register):
        try:
            return self._read(fc, register)
        except OSError:
            self.close()
            return self._read(fc, register)

    def _read(self, fc, register):
        if self.sock is None:
            self.sock = socket.create_connection(self.address, timeout=5)
        self.tid = (self.tid + 1) & 0xFFFF
        self.sock.sendall(struct.pack('>HHHBBHH', self.tid, 0, 6, self.unit, fc, register, 1))
        response = self._recv(9)
        if response[7] & 0x80:
            return None
        payload = self._recv(response[8])
        return struct.unpack('>h', payload[:2])[0]

    def _recv(self, n):
        data = b''
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError('connection closed')
            data += chunk
        return data

    def close(self):
        if self.sock is not None:
            self.sock.close()
        self.sock = None


def unsigned(value):
    return value & 0xFFFF


# Linear fit of 1-minute heat pump power, measured with a meter from 2022-05 to 2024-01.
STANDBY_WATTS = 12
HOT_WATER_STATES = {'WARMWASSERBETRIEB', 'LEGIONELLENSCHUTZ'}


def estimated_power(request_ratio, outside, flow, state):
    if request_ratio <= 0:
        return STANDBY_WATTS
    lift = flow - outside
    hot_water = state in HOT_WATER_STATES
    power = (408.4 + 9.0 * request_ratio + 0.4 * request_ratio * lift - 5.51 * lift
             + hot_water * (828.04 - 12.67 * request_ratio))
    return max(150, round(power))


def collect(client, heater1_watts):
    """Returns the metric lines and the decoded values."""
    lines = []
    values = {}
    for metric, kind, fc, register, scale, help_text in REGISTERS:
        value = client.read(fc, register)
        if value is None or value in NO_VALUE:
            continue
        if scale == 1:
            value = unsigned(value)
        values[metric] = round(value * scale, 2)
        name = 'wemportal_' + metric
        lines += [f'# HELP {name} {help_text}', f'# TYPE {name} {kind}', f'{name} {values[metric]}']
    for metric, fc, register, names, help_text in STATE_REGISTERS:
        value = client.read(fc, register)
        if value is None or value in NO_VALUE:
            continue
        label = names[value] if isinstance(names, list) and value < len(names) else (
            names.get(value, str(value)) if isinstance(names, dict) else str(value))
        values[metric] = label
        name = 'wemportal_' + metric
        lines += [f'# HELP {name} {help_text}', f'# TYPE {name} gauge', f'{name} {value}',
                  f'# HELP {name}_info {help_text}', f'# TYPE {name}_info gauge', f'{name}_info{{value="{label}"}} 1']
    inputs = ('performance_request_ratio', 'current_outside_temperature_celsius',
              'water_inlet_temperature_celsius', 'operating_state')
    if all(k in values for k in inputs):
        power = estimated_power(*(values[k] for k in inputs))
        if values.get('heating1_state', 0) > 0:
            power += heater1_watts
        name = 'wemportal_heatpump_estimated_power_watts'
        lines += [f'# HELP {name} Geschätzte elektrische Leistung der Wärmepumpe, kein Messwert',
                  f'# TYPE {name} gauge', f'{name} {power}']
    return lines, values


def log(message):
    print(message, file=sys.stderr, flush=True)


WEB_URL = 'https://www.wemportal.com/Web/'
LOGIN_URL = WEB_URL + 'Login.aspx'
MAIN_URL = WEB_URL + 'Default.aspx'
USER_AGENT = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/142.0.0.0 Safari/537.36')
REFRESH_BUTTON_ID = 'ctl00_DeviceContextControl1_RefreshDeviceDataButton'
TIMER_TARGET = 'ctl00$DeviceContextControl1$timerUpdateData'
TAB_TARGET = 'ctl00$SubMenuControl1$subMenu'
TAB_STATE_FIELD = 'ctl00_SubMenuControl1_subMenu_ClientState'
TAB_STATE = (
    '{"logEntries":[{"Type":3},{"Type":1,"Index":"0","Data":{"text":"Overview","value":"110"}},'
    '{"Type":1,"Index":"1","Data":{"text":"System:+dom","value":""}},'
    '{"Type":1,"Index":"2","Data":{"text":"User","value":"222"}},'
    '{"Type":1,"Index":"3","Data":{"text":"Expert","value":"223","selected":true}},'
    '{"Type":1,"Index":"4","Data":{"text":"Statistics","value":"225"}},'
    '{"Type":1,"Index":"5","Data":{"text":"Data+Loggers","value":"224"}}],"selectedItemIndex":"3"} ')
EXPERT_TAB_INDEX = '3'
TIMER_RUNNING = re.compile(r'"enabled":true,[^}]*"uniqueID":"ctl00\$DeviceContextControl1\$timerUpdateData"')
REFRESH_FIRST_CHECK = 10
REFRESH_CHECK_INTERVAL = 5
REFRESH_TIMEOUT = 60
MODBUS_MAX_AGE = 60
BLOCK_BACKOFF = (30 * 60, 6 * 3600)
ERROR_BACKOFF_MAX = 3600

# (group, name, metric, type, unit, help). Values that Modbus reports too are left out; the statistics are
# kept under web_ names because they have decimals and Modbus reads 0 for month and year.
PORTAL_VALUES = [
    ('Heizkreis', 'AT Mittelwert', 'average_outside_temperature_celsius', 'gauge', '°C',
     'Außentemperatur Mittelwert'),
    ('Heizkreis', 'AT Langzeitwert', 'longtime_outside_temperature_celsius', 'gauge', '°C',
     'Außentemperatur Langzeitwert'),
    ('Wärmepumpe', 'Solltemperatur', 'heatpump_set_temperature_celsius', 'gauge', '°C',
     'Solltemperatur Wärmepumpe'),
    ('Wärmepumpe', 'Schaltdifferenz dynamisch', 'dynamic_switch_temperature_difference_kelvin', 'gauge', 'K',
     'Schaltdifferenz dynamisch'),
    ('Wärmepumpe', 'Drehzahl Pumpe M1', 'pump_rotation_ratio', 'gauge', '%', 'Drehzahl Pumpe M1 in %'),
    ('Wärmepumpe', 'Volumenstrom', 'volume_flow_cubicmeter_per_hour', 'gauge', 'm3/h', 'Volumenstrom'),
    ('Wärmepumpe', 'Soll Frequenz Verdichter', 'set_frequency_compressor_hertz', 'gauge', 'Hz',
     'Sollfrequenz Verdichter'),
    ('Wärmepumpe', 'Ist Frequenz Verdichter', 'frequency_compressor_hertz', 'gauge', 'Hz',
     'Istfrequenz Verdichter'),
    ('Wärmepumpe', 'Luftansaugtemperatur', 'air_inlet_temperature_celsius', 'gauge', '°C',
     'Luftansaugtemperatur'),
    ('Wärmepumpe', 'Wärmetauscher AG Eintritt', 'outside_heat_exchanger_inlet_temperature_celsius', 'gauge', '°C',
     'Wärmetauscher Außengerät Eintritt'),
    ('Wärmepumpe', 'Wärmetauscher AG Mitte', 'outside_heat_exchanger_middle_temperature_celsius', 'gauge', '°C',
     'Wärmetauscher Außengerät Mitte'),
    ('Wärmepumpe', 'Druckgas', 'pressure_gas_temperature_celsius', 'gauge', '°C', 'Druckgastemperatur'),
    ('Wärmepumpe', 'Wärmetauscher Innen', 'inside_heat_exchanger_temperature_celsius', 'gauge', '°C',
     'Wärmetauscher innen'),
    ('Wärmepumpe', 'Kältemittel Innen', 'refrigerant_inside_temperature_celsius', 'gauge', '°C',
     'Kältemitteltemperatur innen'),
    ('Wärmepumpe', 'Betriebsstd. Verdichter', 'compressor_operating_hours', 'counter', 'h',
     'Betriebsstunden Verdichter'),
    ('Wärmepumpe', 'Schaltspiele Verdichter', 'compressor_cycles_total', 'counter', '', 'Schaltspiele Verdichter'),
    ('Wärmepumpe', 'Schaltspiele Abtauen', 'defrosting_cycles_total', 'counter', '', 'Schaltspiele Abtauen'),
    ('2. WEZ', 'Betriebsstunden E1', 'heating1_operating_hours', 'counter', 'h', 'Betriebsstunden E-Heizung 1'),
    ('2. WEZ', 'Betriebsstunden E2', 'heating2_operating_hours', 'counter', 'h', 'Betriebsstunden E-Heizung 2'),
    ('2. WEZ', 'Schaltspiele E2', 'heating2_cycles_total', 'counter', '', 'Schaltspiele E-Heizung 2'),
] + [
    ('Statistik', f'{label} {period}', f'web_{metric}_energy_{suffix}', 'gauge', 'kWh',
     f'{label} {period} in kWh (WEM-Portal)')
    for period, suffix in (('Tag', 'per_day'), ('Monat', 'per_month'), ('Jahr', 'per_year'))
    for label, metric in (('th. Energie Heizen', 'heating'), ('th. Energie WW', 'water'),
                          ('th. Energie gesamt', 'total'), ('elektrische Energie', 'electrical'))
]
PORTAL_INFO = {
    ('Wärmepumpe', 'Version WWP-SG'): 'wwp_sg',
    ('Wärmepumpe', 'Version WWP-CPU'): 'wwp_cpu',
    ('Wärmepumpe', 'Außengerät Variante'): 'outdoor_unit',
}
VALVE = ('Wärmepumpe', 'Stellung Umschaltventil')
# (portal cell, unit, Modbus value, tolerance): a refresh that disagrees with Modbus is an old snapshot.
FRESHNESS_CHECKS = [
    (('Heizkreis', 'Außentemperatur'), '°C', 'current_outside_temperature_celsius', 1.0),
    (('Heizkreis', 'Vorlauftemperatur'), '°C', 'water_inlet_temperature_celsius', 3.0),
    (('2. WEZ', 'Schaltspiele E1'), '', 'heating1_cycles_total', 1),
]
COMPRESSOR_FREQUENCY = ('Wärmepumpe', 'Ist Frequenz Verdichter')
NUMBER = re.compile(r'(-?\d+(?:[.,]\d+)?)\s*(\S*)')


def squash(text):
    return ' '.join(text.split())


class PortalPage(html.parser.HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.fields = {}
        self.login = False
        self.device_page = False
        self.refreshing = bool(TIMER_RUNNING.search(body))
        self.cells = {}
        self._group = self._name = self._value = None
        self._capture = None
        self._text = []
        self.feed(body)
        self.close()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get('class') or '').split()
        if tag == 'input' and a.get('name'):
            if a.get('type') == 'hidden':
                self.fields[a['name']] = a.get('value') or ''
            if a['name'] == 'ctl00$content$tbxUserName':
                self.login = True
        if a.get('id') == REFRESH_BUTTON_ID:
            self.device_page = True
            self.refreshing |= 'rbDisabled' in classes
        if tag in ('th', 'td'):
            if 'simpleDataHeaderTextCell' in classes:
                self._capture = 'group'
            elif 'simpleDataNameCell' in classes:
                self._capture = 'name'
            elif 'simpleDataValueCell' in classes or 'simpleDataValueEnumCell' in classes:
                self._capture = 'value'
            self._text = []

    def handle_data(self, data):
        if self._capture:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag in ('th', 'td') and self._capture:
            setattr(self, '_' + self._capture, squash(''.join(self._text)))
            self._capture = None
        elif tag == 'tr' and self._group and self._name and self._value is not None:
            self.cells[(self._group, self._name)] = self._value
            self._name = self._value = None


def parse_number(text, unit):
    if unit == 'Hz' and text == 'Aus':
        return 0.0
    match = NUMBER.fullmatch(text)
    if not match or match.group(2).casefold() != unit.casefold():
        return None
    return float(match.group(1).replace(',', '.'))


def label_value(text):
    return text.replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' ')


def portal_lines(cells):
    lines = []
    for group, name, metric, kind, unit, help_text in PORTAL_VALUES:
        value = parse_number(cells.get((group, name), ''), unit)
        if value is None:
            continue
        metric = 'wemportal_' + metric
        lines += [f'# HELP {metric} {help_text}', f'# TYPE {metric} {kind}', f'{metric} {value}']
    if VALVE in cells:
        metric = 'wemportal_crossover_valve_setting_info'
        lines += [f'# HELP {metric} Stellung Umschaltventil', f'# TYPE {metric} gauge',
                  f'{metric}{{value="{label_value(cells[VALVE])}"}} 1']
    labels = ','.join(f'{label}="{label_value(cells[key])}"' for key, label in PORTAL_INFO.items() if key in cells)
    if labels:
        metric = 'wemportal_device_info'
        lines += [f'# HELP {metric} Versionen und Außengerät', f'# TYPE {metric} gauge', f'{metric}{{{labels}}} 1']
    return lines


class Blocked(Exception):
    pass


class PortalError(Exception):
    pass


class PageError(PortalError):
    """A login, error or unknown page where the device page was expected."""


class StaleData(PortalError):
    pass


class WemPortal:
    """Polls the Fachmann tab in a background thread. Posts only the tab switch and the timer: other
    postbacks change settings."""

    def __init__(self, username, password, interval):
        self.username = username
        self.password = password
        self.interval = interval
        self.lock = threading.Lock()
        self.lines = []
        self.last_success = 0
        self.up = 0
        self.blocked = 0
        self.requests = 0
        self.logins = 0
        self.refresh_failures = 0
        self.poll_requests = 0
        self.refresh_seconds = 0
        self.modbus = (0, {})
        self.previous_cells = None
        self.page = None
        self.opener = None

    def metrics(self):
        with self.lock:
            fresh = time.time() - self.last_success <= 3 * self.interval
            lines = list(self.lines) if fresh else []
            health = [
                ('up', 'gauge', self.up, '1 if the last poll of the WEM portal got fresh values'),
                ('last_success_timestamp_seconds', 'gauge', self.last_success,
                 'Time of the last poll of the WEM portal with confirmed fresh values'),
                ('blocked', 'gauge', self.blocked, '1 while backing off after HTTP 403 or 429'),
                ('requests_total', 'counter', self.requests, 'HTTP requests sent to the WEM portal'),
                ('logins_total', 'counter', self.logins, 'Logins to the WEM portal'),
                ('refresh_failures_total', 'counter', self.refresh_failures,
                 'Polls whose refresh did not finish or gave old values'),
                ('poll_requests', 'gauge', self.poll_requests, 'HTTP requests of the last poll'),
                ('refresh_seconds', 'gauge', self.refresh_seconds,
                 'Seconds from the tab switch to the finished refresh in the last successful poll'),
            ]
        for name, kind, value, help_text in health:
            name = 'wemportal_web_' + name
            lines += [f'# HELP {name} {help_text}', f'# TYPE {name} {kind}', f'{name} {value}']
        return lines

    def run(self):
        failures = blocks = 0
        while True:
            start = time.monotonic()
            requests_before = self.requests
            try:
                lines = self.poll()
                with self.lock:
                    self.lines, self.last_success, self.up, self.blocked = lines, time.time(), 1, 0
                failures = blocks = 0
                wait = self.interval
            except Blocked as e:
                self.page = None
                wait = min(BLOCK_BACKOFF[0] * 2 ** blocks, BLOCK_BACKOFF[1])
                blocks += 1
                with self.lock:
                    self.up, self.blocked = 0, 1
                log(f'wemportal: HTTP {e}, backing off {wait // 60} min')
            except Exception as e:
                failures += 1
                wait = min(self.interval * 2 ** (failures - 1), max(self.interval, ERROR_BACKOFF_MAX))
                with self.lock:
                    self.up = 0
                    if isinstance(e, StaleData):
                        self.refresh_failures += 1
                log(f'wemportal: {type(e).__name__}: {e}, next try in {wait} s')
            with self.lock:
                self.poll_requests = self.requests - requests_before
            time.sleep(max(0.0, start + wait - time.monotonic()))

    def poll(self):
        try:
            return self._poll_once()
        except PageError as e:
            log(f'wemportal: {e}, logging in again')
            self.page = None
            return self._poll_once()

    def _poll_once(self):
        if self.page is None:
            self.page = self._login()
        started = time.monotonic()
        page = self._device_page(self._postback(self.page, TAB_TARGET, EXPERT_TAB_INDEX, {TAB_STATE_FIELD: TAB_STATE}))
        time.sleep(REFRESH_FIRST_CHECK)
        while True:
            page = self._device_page(self._postback(page, TIMER_TARGET))
            self.page = page
            if not page.refreshing:
                break
            if time.monotonic() + REFRESH_CHECK_INTERVAL - started > REFRESH_TIMEOUT:
                raise StaleData(f'refresh not finished after {REFRESH_TIMEOUT} s')
            time.sleep(REFRESH_CHECK_INTERVAL)
        refresh_seconds = time.monotonic() - started
        if not page.cells:
            raise PageError('no Fachmann table on the page')
        compared = self._check_fresh(page.cells)
        log(f'wemportal: fresh after {refresh_seconds:.0f} s, portal/Modbus: {compared}')
        lines = portal_lines(page.cells)
        self.previous_cells = page.cells
        with self.lock:
            self.refresh_seconds = round(refresh_seconds, 1)
        return lines

    def _check_fresh(self, cells):
        """Returns the compared values as text for the log."""
        updated, modbus = self.modbus
        if time.monotonic() - updated > MODBUS_MAX_AGE:
            modbus = {}
        compared = []
        for key, unit, metric, tolerance in FRESHNESS_CHECKS:
            portal = parse_number(cells.get(key, ''), unit)
            compared.append(f'{key[1]} {portal}/{modbus.get(metric)}')
            if portal is not None and metric in modbus and abs(portal - modbus[metric]) > tolerance:
                raise StaleData(f'{key[1]} {portal} differs from Modbus {modbus[metric]}')
        if cells == self.previous_cells and parse_number(cells.get(COMPRESSOR_FREQUENCY, ''), 'Hz'):
            raise StaleData('same values as the last poll while the compressor runs')
        compared.append(f"Betrieb {cells.get(('Wärmepumpe', 'Betrieb'))}/{modbus.get('operating_state')}")
        return ', '.join(compared)

    @staticmethod
    def _device_page(page):
        if page.login:
            raise PageError('session expired')
        if not page.device_page:
            raise PageError('unexpected page, maybe an error or maintenance page')
        return page

    def _login(self):
        jar = http.cookiejar.CookieJar()
        jar.set_cookie(http.cookiejar.Cookie(
            0, 'AspxAutoDetectCookieSupport', '1', None, False, 'www.wemportal.com', True, False,
            '/', True, False, None, False, None, None, {}))
        portal = self

        class CountingRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                portal._count()
                return super().redirect_request(*args)

        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), CountingRedirect())
        with self.lock:
            self.logins += 1
        page = self._request(LOGIN_URL)
        page = self._request(LOGIN_URL, dict(page.fields, **{
            'ctl00$content$tbxUserName': self.username,
            'ctl00$content$tbxPassword': self.password,
            'ctl00$content$btnLogin': 'Anmelden'}))
        if page.login:
            raise PortalError('login failed')
        return page

    def _postback(self, page, target, argument='', extra=None):
        return self._request(MAIN_URL, dict(page.fields, __EVENTTARGET=target, __EVENTARGUMENT=argument,
                                            **(extra or {})))

    def _count(self):
        with self.lock:
            self.requests += 1

    def _request(self, url, form=None):
        self._count()
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        request = urllib.request.Request(url, data=data, headers={
            'User-Agent': USER_AGENT, 'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8',
            'Accept-Language': 'de-DE,de;q=0.9,en;q=0.8'})
        try:
            with self.opener.open(request, timeout=60) as response:
                body = response.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise Blocked(e.code) from None
            raise PageError(f'HTTP {e.code} from {url}') from None
        return PortalPage(body.decode('utf-8', 'replace'))


def read_credential(directory, name):
    with open(os.path.join(directory, name), encoding='utf-8') as f:
        return f.read().rstrip('\r\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', required=True)
    parser.add_argument('--port', type=int, default=502)
    parser.add_argument('--unit', type=int, default=1)
    parser.add_argument('--listen', default='0.0.0.0:9808')
    parser.add_argument('--heater1-watts', type=int, default=3500,
                        help='electrical power of heater E1, added to the estimate while it is on '
                             '(default: the controller setting "Effizienz" of E1)')
    parser.add_argument('--wemportal', action='store_true', help='also poll the Fachmann tab of the WEM portal')
    parser.add_argument('--wemportal-interval', type=int, default=300, help='seconds between portal polls')
    parser.add_argument('--wemportal-credentials-dir', default=os.environ.get('CREDENTIALS_DIRECTORY'),
                        help='directory with the files wemportal-username and wemportal-password '
                             '(default: $CREDENTIALS_DIRECTORY)')
    args = parser.parse_args()
    if args.wemportal and args.wemportal_interval < 60:
        parser.error('--wemportal-interval must be at least 60')
    if args.wemportal and not args.wemportal_credentials_dir:
        parser.error('--wemportal needs --wemportal-credentials-dir or $CREDENTIALS_DIRECTORY')

    client = ModbusClient(args.host, args.port, args.unit)
    lock = threading.Lock()
    portal = None
    if args.wemportal:
        portal = WemPortal(read_credential(args.wemportal_credentials_dir, 'wemportal-username'),
                           read_credential(args.wemportal_credentials_dir, 'wemportal-password'),
                           args.wemportal_interval)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                try:
                    lines, values = collect(client, args.heater1_watts)
                    lines.append('wemportal_up 1')
                    if portal:
                        portal.modbus = (time.monotonic(), values)
                except OSError as e:
                    client.close()
                    self.log_message('modbus error: %s', e)
                    lines = ['wemportal_up 0']
            if portal:
                lines += portal.metrics()
            body = ('\n'.join(lines) + '\n').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; version=0.0.4; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *a):
            if 'modbus' in fmt:
                super().log_message(fmt, *a)

    host, port = args.listen.rsplit(':', 1)
    server = ThreadingHTTPServer((host, int(port)), Handler)
    if portal:
        threading.Thread(target=portal.run, daemon=True).start()
    server.serve_forever()


if __name__ == '__main__':
    main()
