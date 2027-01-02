import json
import threading
import unittest
from decimal import Decimal
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from strategos.ui import UiInputError, _handler, calculate_payload


def payload(**changes):
    values = {
        "mode": "quantity",
        "direction": "buy",
        "entry": "10",
        "exit": "10.05",
        "lot": "100",
        "tick": "0.01",
        "max_quantity": "1000000",
        "max_price": "1000",
        "fixed_cost": "2",
        "bilateral_rate": "0.0001",
        "quantity": "500",
        "provision_type": "none",
    }
    values.update(changes)
    return values


class UiCalculationTests(unittest.TestCase):
    def test_quantity_uses_core_math_and_preserves_decimal_strings(self):
        response = calculate_payload(payload())
        result = response["result"]
        self.assertEqual(response["mode"], "quantity")
        self.assertEqual(result["quantity"], 500)
        self.assertIsInstance(result["B"], str)
        self.assertEqual(Decimal(result["B"]), Decimal("25"))
        self.assertEqual(result["C"], "3.002500")
        self.assertEqual(result["N"], "21.997500")
        self.assertIsNone(result["L"])

    def test_objective_with_fixed_provision_uses_core_search(self):
        response = calculate_payload(payload(
            mode="objective",
            goal="25",
            provision_type="fixed",
            provision_value="0",
        ))
        self.assertEqual(response["result"]["status"], "CALCULATED")
        self.assertEqual(response["result"]["required_quantity"], 600)
        self.assertEqual(response["result"]["calculation"]["L"], "26.797000")

    def test_missing_provision_remains_indeterminate(self):
        result = calculate_payload(payload(mode="objective", goal="25"))["result"]
        self.assertEqual(result["status"], "UNDETERMINED")
        self.assertEqual(result["reason"], "PENDING_CONFIGURATION:PROVISION")

    def test_displacement_risk_and_capital_modes_reach_core(self):
        displacement = calculate_payload(payload(
            mode="displacement",
            quantity="400",
            goal="20",
            provision_type="fixed",
            provision_value="0",
        ))["result"]
        self.assertEqual(displacement["displacement"], "0.06")
        self.assertEqual(displacement["exit_price"], "10.06")

        risk = calculate_payload(payload(
            mode="risk",
            adverse_exit="9.95",
            trade_budget="30",
            daily_budget="30",
        ))["result"]
        self.assertEqual(risk["risk_quantity"], 500)
        self.assertEqual(risk["estimated_loss"], "27.997500")

        capital = calculate_payload(payload(
            mode="capital",
            exposure_budget="4000",
            margin_quantity_limit="450",
            liquidity_quantity_limit="700",
            adverse_exit="9.95",
            trade_budget="30",
            daily_budget="30",
            goal="25",
            selected_quantity="400",
            provision_type="fixed",
            provision_value="0",
        ))["result"]
        self.assertEqual(capital["admissible_quantity"], 400)
        self.assertEqual(capital["selected_quantity"], 400)
        self.assertEqual(capital["objective_status"], "GOAL_INCOMPATIBLE")

    def test_rejects_non_string_and_non_finite_decimal_inputs(self):
        with self.assertRaisesRegex(UiInputError, "deve ser texto"):
            calculate_payload(payload(entry=10.0))
        with self.assertRaisesRegex(UiInputError, "deve ser finito"):
            calculate_payload(payload(entry="NaN"))

    def test_accepts_portuguese_decimal_comma(self):
        result = calculate_payload(payload(entry="10,00"))["result"]
        self.assertEqual(Decimal(result["B"]), Decimal("25"))
        with self.assertRaisesRegex(UiInputError, "separador decimal"):
            calculate_payload(payload(entry="1.000,00"))

    def test_rejects_unknown_mode(self):
        with self.assertRaisesRegex(UiInputError, "Modalidade"):
            calculate_payload(payload(mode="trade"))


class UiHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _handler())
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def test_serves_local_interface_and_calculation_endpoint(self):
        with urlopen(self.url) as response:
            page = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("Simulador financeiro", page)
            self.assertIn("não conecta a corretoras", page)

        request = Request(
            self.url + "/api/calculate",
            data=json.dumps(payload()).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            result = json.loads(response.read())
            self.assertEqual(response.status, 200)
        self.assertEqual(result["result"]["N"], "21.997500")

    def test_bad_request_returns_client_error(self):
        request = Request(
            self.url + "/api/calculate",
            data=json.dumps(payload(entry="NaN")).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as error:
            urlopen(request)
        self.assertEqual(error.exception.code, 400)
        self.assertIn("finito", error.exception.read().decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
