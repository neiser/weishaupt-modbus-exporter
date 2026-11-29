import pathlib
import unittest

import weishaupt_modbus_exporter as exporter

PAGE = (pathlib.Path(__file__).parent / 'expert_page.html').read_text(encoding='utf-8')


def samples(lines):
    return dict(line.rsplit(' ', 1) for line in lines if not line.startswith('#'))


class ExpertPageTest(unittest.TestCase):
    def test_reads_all_cells(self):
        page = exporter.PortalPage(PAGE)
        self.assertEqual(len(page.cells), 49)
        self.assertEqual(page.cells[('2. WEZ', 'Schaltspiele E1')], '4320')
        self.assertEqual(page.cells[('Wärmepumpe', 'Betriebsstd. Verdichter')], '19076 h')
        self.assertFalse(page.login)
        self.assertFalse(page.refreshing)
        self.assertEqual(page.fields['__EVENTVALIDATION'], 'anonymized')
        self.assertEqual(page.fields['ctl00_SubMenuControl1_subMenu_ClientState'], '')

    def test_metrics(self):
        values = samples(exporter.portal_lines(exporter.PortalPage(PAGE).cells))
        self.assertEqual(values['wemportal_volume_flow_cubicmeter_per_hour'], '1.8')
        self.assertEqual(values['wemportal_frequency_compressor_hertz'], '39.0')
        self.assertEqual(values['wemportal_outside_heat_exchanger_inlet_temperature_celsius'], '-3.0')
        self.assertEqual(values['wemportal_compressor_operating_hours'], '19076.0')
        self.assertEqual(values['wemportal_heating2_cycles_total'], '0.0')
        self.assertEqual(values['wemportal_web_total_energy_per_month'], '1569.035')
        self.assertEqual(values['wemportal_web_electrical_energy_per_day'], '16.891')
        self.assertEqual(values['wemportal_crossover_valve_setting_info{value="Heizkreis"}'], '1')
        self.assertEqual(
            values['wemportal_device_info{wwp_sg="V2.0",wwp_cpu="T5.3",outdoor_unit="WWP LS 8-B R-E"}'], '1')
        self.assertEqual(len(values), len(exporter.PORTAL_VALUES) + 2)

    def test_skips_values_that_modbus_has(self):
        names = {line.split('{')[0].split()[0] for line in exporter.portal_lines(exporter.PortalPage(PAGE).cells)
                 if not line.startswith('#')}
        modbus = {'wemportal_' + r[0] for r in exporter.REGISTERS} | {'wemportal_' + r[0] for r in exporter.STATE_REGISTERS}
        self.assertFalse(names & modbus)

    def test_compressor_off(self):
        page = PAGE.replace('39 Hz', 'Aus')
        values = samples(exporter.portal_lines(exporter.PortalPage(page).cells))
        self.assertEqual(values['wemportal_frequency_compressor_hertz'], '0.0')
        self.assertEqual(values['wemportal_set_frequency_compressor_hertz'], '0.0')

    def test_refreshing(self):
        page = PAGE.replace('rbImageButton RefreshDeviceDataButton', 'rbImageButton rbDisabled RefreshDeviceDataButton')
        self.assertTrue(exporter.PortalPage(page).refreshing)

    def test_login_page(self):
        page = exporter.PortalPage('<form><input type="hidden" name="__VIEWSTATE" value="x" />'
                                   '<input name="ctl00$content$tbxUserName" type="text" /></form>')
        self.assertTrue(page.login)
        self.assertEqual(page.fields, {'__VIEWSTATE': 'x'})


class ParseNumberTest(unittest.TestCase):
    def test_units(self):
        self.assertEqual(exporter.parse_number('1.8m3/h', 'm3/h'), 1.8)
        self.assertEqual(exporter.parse_number('3,0 °C', '°C'), 3.0)
        self.assertEqual(exporter.parse_number('57.006 KWh', 'kWh'), 57.006)
        self.assertEqual(exporter.parse_number('48759', ''), 48759)
        self.assertIsNone(exporter.parse_number('39 Hz', '°C'))
        self.assertIsNone(exporter.parse_number('--', '°C'))
        self.assertIsNone(exporter.parse_number('Aus', '°C'))


class EstimatedPowerTest(unittest.TestCase):
    def test_heater1_adds_power(self):
        class Client:
            def __init__(self, heater):
                self.values = {30001: 40, 33103: 38, 33104: 345, 33101: 19, 34104: heater}

            def read(self, fc, register):
                return self.values.get(register, -32768)

        def power(heater):
            return int(samples(exporter.collect(Client(heater), 3500))['wemportal_heatpump_estimated_power_watts'])

        self.assertEqual(power(1) - power(0), 3500)


if __name__ == '__main__':
    unittest.main()
