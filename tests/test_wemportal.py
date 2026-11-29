import pathlib
import time
import unittest
from unittest import mock

import weishaupt_modbus_exporter as exporter

FIXTURES = pathlib.Path(__file__).parent
DONE, UPDATING, LOGIN, ERROR = (
    (FIXTURES / name).read_text(encoding='utf-8')
    for name in ('expert_page_done.html', 'expert_page_updating.html', 'login_page.html', 'error_page.html'))


def samples(lines):
    return dict(line.rsplit(' ', 1) for line in lines if not line.startswith('#'))


class ExpertPageTest(unittest.TestCase):
    def test_done(self):
        page = exporter.PortalPage(DONE)
        self.assertEqual(len(page.cells), 49)
        self.assertEqual(page.cells[('2. WEZ', 'Schaltspiele E1')], '4320')
        self.assertEqual(page.cells[('Wärmepumpe', 'Betriebsstd. Verdichter')], '19076 h')
        self.assertTrue(page.device_page)
        self.assertFalse(page.login)
        self.assertFalse(page.refreshing)
        self.assertEqual(page.fields['__EVENTVALIDATION'], 'anonymized')
        self.assertEqual(page.fields['ctl00_SubMenuControl1_subMenu_ClientState'], '')

    def test_updating(self):
        page = exporter.PortalPage(UPDATING)
        self.assertTrue(page.device_page)
        self.assertTrue(page.refreshing)

    def test_each_refresh_marker_counts(self):
        button_only = DONE.replace('rbImageButton RefreshDeviceDataButton', 'rbImageButton rbDisabled RefreshDeviceDataButton')
        timer_only = DONE.replace('{"enabled":false,', '{"enabled":true,')
        self.assertTrue(exporter.PortalPage(button_only).refreshing)
        self.assertTrue(exporter.PortalPage(timer_only).refreshing)

    def test_login_page(self):
        page = exporter.PortalPage(LOGIN)
        self.assertTrue(page.login)
        self.assertFalse(page.device_page)
        self.assertEqual(page.fields['__VIEWSTATE'], 'anonymized')

    def test_error_page(self):
        page = exporter.PortalPage(ERROR)
        self.assertFalse(page.login)
        self.assertFalse(page.device_page)
        self.assertEqual(page.cells, {})

    def test_metrics(self):
        values = samples(exporter.portal_lines(exporter.PortalPage(DONE).cells))
        self.assertEqual(values['wemportal_volume_flow_cubicmeter_per_hour'], '1.8')
        self.assertEqual(values['wemportal_frequency_compressor_hertz'], '39.0')
        self.assertEqual(values['wemportal_outside_heat_exchanger_inlet_temperature_celsius'], '-3.0')
        self.assertEqual(values['wemportal_compressor_operating_hours'], '19076.0')
        self.assertEqual(values['wemportal_heating2_cycles_total'], '0.0')
        self.assertEqual(values['wemportal_total_energy_per_month'], '1569.035')
        self.assertEqual(values['wemportal_electrical_energy_per_year'], '390.251')
        self.assertNotIn('wemportal_inside_heat_exchanger_temperature_celsius', values)
        self.assertEqual(values['wemportal_crossover_valve_setting_info{value="Heizkreis"}'], '1')
        self.assertEqual(
            values['wemportal_device_info{wwp_sg="V2.0",wwp_cpu="T5.3",outdoor_unit="WWP LS 8-B R-E"}'], '1')
        self.assertEqual(len(values), len(exporter.PORTAL_VALUES) + 2)

    def test_skips_values_that_modbus_has(self):
        names = {line.split('{')[0].split()[0] for line in exporter.portal_lines(exporter.PortalPage(DONE).cells)
                 if not line.startswith('#')}
        modbus = {'wemportal_' + r[0] for r in exporter.REGISTERS + exporter.STATE_REGISTERS}
        self.assertFalse(names & modbus)

    def test_compressor_off(self):
        values = samples(exporter.portal_lines(exporter.PortalPage(DONE.replace('39 Hz', 'Aus')).cells))
        self.assertEqual(values['wemportal_frequency_compressor_hertz'], '0.0')
        self.assertEqual(values['wemportal_set_frequency_compressor_hertz'], '0.0')


class ParseNumberTest(unittest.TestCase):
    def test_units(self):
        self.assertEqual(exporter.parse_number('1.8m3/h', 'm3/h'), 1.8)
        self.assertEqual(exporter.parse_number('3,0 °C', '°C'), 3.0)
        self.assertEqual(exporter.parse_number('57.006 KWh', 'kWh'), 57.006)
        self.assertEqual(exporter.parse_number('48759', ''), 48759)
        self.assertIsNone(exporter.parse_number('39 Hz', '°C'))
        self.assertIsNone(exporter.parse_number('--', '°C'))
        self.assertIsNone(exporter.parse_number('Aus', '°C'))


@mock.patch.object(exporter.time, 'sleep', lambda seconds: None)
class PollTest(unittest.TestCase):
    def portal(self, *responses):
        portal = exporter.WemPortal('user', 'password', 180)
        portal.page = exporter.PortalPage(DONE)
        replies = [exporter.PortalPage(r) for r in responses]
        portal.sent = []

        def request(url, form=None):
            portal.sent.append(form.get('__EVENTTARGET') if form else url)
            return replies.pop(0)

        def login():
            portal.logins += 1
            return exporter.PortalPage(DONE)

        portal._request = request
        portal._login = login
        return portal

    def test_waits_for_the_refresh(self):
        portal = self.portal(UPDATING, UPDATING, UPDATING, DONE)
        self.assertIn('wemportal_frequency_compressor_hertz 39.0', portal.poll())
        self.assertEqual(portal.sent, [exporter.TAB_TARGET] + [exporter.TIMER_TARGET] * 3)
        self.assertEqual(portal.logins, 0)

    def test_refresh_timeout(self):
        portal = self.portal(UPDATING, UPDATING)
        with mock.patch.object(exporter, 'REFRESH_TIMEOUT', 0), self.assertRaises(exporter.StaleData):
            portal.poll()
        self.assertEqual(len(portal.sent), 2)

    def test_logs_in_again_when_the_session_expired(self):
        portal = self.portal(LOGIN, UPDATING, DONE)
        portal.poll()
        self.assertEqual(portal.logins, 1)

    def test_logs_in_again_only_once(self):
        portal = self.portal(ERROR, ERROR)
        with self.assertRaises(exporter.PageError):
            portal.poll()
        self.assertEqual(portal.logins, 1)
        self.assertEqual(len(portal.sent), 2)

    def test_missing_table(self):
        portal = self.portal(UPDATING, DONE.replace('simpleDataNameCell', 'other'), UPDATING, DONE)
        portal.poll()
        self.assertEqual(portal.logins, 1)

    def test_old_snapshot_disagrees_with_modbus(self):
        portal = self.portal(UPDATING, DONE)
        portal.modbus = (time.monotonic(), {'current_outside_temperature_celsius': 9.0})
        with self.assertRaises(exporter.StaleData):
            portal.poll()

    def test_agrees_with_modbus(self):
        portal = self.portal(UPDATING, DONE)
        portal.modbus = (time.monotonic(), {'current_outside_temperature_celsius': 4.3, 'lwt_temperature_celsius': 33.0,
                                            'heating1_cycles_total': 4320})
        portal.poll()

    def test_same_values_while_the_compressor_runs(self):
        portal = self.portal(UPDATING, DONE, UPDATING, DONE)
        portal.poll()
        with self.assertRaises(exporter.StaleData):
            portal.poll()


class EstimatedPowerTest(unittest.TestCase):
    def test_heater1_adds_power(self):
        class Client:
            def __init__(self, heater):
                self.values = {30001: 40, 33103: 38, 33104: 345, 33101: 19, 34104: heater}

            def read(self, fc, register):
                return self.values.get(register, -32768)

        def power(heater):
            lines, _ = exporter.collect(Client(heater), 3500)
            return int(samples(lines)['wemportal_heatpump_estimated_power_watts'])

        self.assertEqual(power(1) - power(0), 3500)


if __name__ == '__main__':
    unittest.main()
