"""The printed handover: content, access and a real PDF."""
from datetime import timedelta
import io

from lxml import html

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged
from odoo.tools.pdf import PdfFileReader

from .common import RescueCase

REPORT = "shift_rescue.action_report_handover"


@tagged("post_install", "-at_install")
class TestReport(RescueCase):
    def report(self, user):
        return self.env["ir.actions.report"].with_user(user)

    def text(self, scenario, user=None):
        content, kind = self.report(user or self.viewer)._render_qweb_html(REPORT, scenario.ids)
        self.assertEqual(kind, "html")
        page = html.fromstring(content).xpath("//div[hasclass('o_shift_rescue_handover')]",
                                              extensions=self._xpath())[0]
        for style in page.findall(".//style"):
            style.text = ""
        for cell in page.iter("td", "th"):
            cell.tail = " "
        for word in page.xpath(".//span[@class='to']"):
            word.text = " to "
        return " ".join(page.text_content().split())

    def _xpath(self):
        def hasclass(context, *names):
            return set(names) <= set((context.context_node.get("class") or "").split())
        return {(None, "hasclass"): hasclass}

    def pdf(self, scenario):
        with self.allow_pdf_render():  # wkhtmltopdf loads its styles over HTTP.
            content, kind = self.report(self.viewer).with_context(
                force_report_rendering=True)._render_qweb_pdf(REPORT, scenario.ids)
        self.assertEqual(kind, "pdf")
        self.assertTrue(content.startswith(b"%PDF-"))
        return PdfFileReader(io.BytesIO(content))

    def test_proposal_says_that_it_is_not_applied(self):
        scenario = self.scenario()
        scenario.action_submit(self.option(self.simulate(scenario), 2).id)
        text = self.text(scenario)
        self.assertIn("Not applied. This plan has not changed the schedule in Odoo.", text)
        self.assertIn("Status: Awaiting approval", text)
        self.assertIn("Approved Not approved", text)
        self.assertIn("2 of 6 operations changed, 1 of 3 orders late, 60 minutes late", text)
        self.assertIn("Proven best in this window", text)
        self.assertIn("60 min late", text)
        self.assertIn("Changed: Binding B, 10:00 to 11:00", text)
        self.assertNotIn("Applied to Odoo", text)

    def test_applied_plan_names_people_times_and_slots(self):
        review = self.approved(3)
        self.assertEqual(review.action_apply()["status"], "applied")
        text = self.text(review)
        self.assertIn("Applied to Odoo.", text)
        self.assertNotIn("Not applied", text)
        for expected in (
                review.name, self.env.company.name, "Binding A stopped for a motor repair",
                self.planner.name, self.supervisor.name, "Timezone of all times Europe/Brussels",
                "3 of 6 operations changed, 0 of 3 orders late",
                "NB/101 Bind Binding A, 08:00 to 09:00 Same slot",
                "NB/102 Bind Binding A, 09:00 to 10:00 Changed: Binding B, 09:00 to 10:00",
                "NB/103 Bind Binding B, 09:00 to 10:00 Changed: Binding B, 10:00 to 11:00",
                "NB/103 Pack Packing, 10:30 to 11:00 Changed: Packing, 11:00 to 11:30",
                review.sudo().run_id.fingerprint[:12]):
            self.assertIn(expected, text)
        self.assertEqual(text.count("Changed:"), 3)

    def test_scenario_without_a_run(self):
        text = self.text(self.scenario(outage=None))
        self.assertIn("No comparison has been made yet", text)
        self.assertIn("Outage None", text)
        self.assertIn("Binding A, 08:00 to 09:00", text)
        self.assertIn("Not applied.", text)

    def test_run_without_a_proposal(self):
        scenario = self.scenario()
        self.simulate(scenario)
        text = self.text(scenario)
        self.assertIn("No plan has been proposed yet", text)
        self.assertNotIn("Changed:", text)

    def period(self, scenario, kind, station, start, end):
        scenario.write({"period_ids": [Command.create({
            "kind": kind, "workcenter_id": self.centers[station].id,
            "date_start": self.at(start), "date_end": self.at(end)})]})

    def test_every_stop_and_the_slack_are_listed(self):
        scenario = self.scenario()
        self.period(scenario, "stop", "pack", "12:30", "13:00")
        scenario.write({"horizon_end": self.at("14:00")})
        self.simulate(scenario)
        text = self.text(scenario)
        first, second = text.index("Binding A, "), text.index("Packing, ")
        self.assertLess(text.index("Outage"), first)
        self.assertLess(first, second)
        self.assertIn("12:30 to ", text)
        self.assertNotIn("What if", text)
        scenario.action_submit(self.option(scenario.sudo().run_id, 3).id)
        self.assertIn("On time, no time to spare", self.text(scenario))

    def test_what_if_is_marked_as_not_applicable(self):
        scenario = self.scenario()
        self.period(scenario, "extra", "b", "12:00", "14:00")
        scenario.write({"horizon_end": self.at("14:00")})
        self.assertTrue(self.simulate(scenario).what_if)
        text = self.text(scenario)
        self.assertIn("What if only, not applicable.", text)
        self.assertIn("cannot be proposed or applied", text)
        self.assertIn("Extra working time, assumed for a comparison only: Binding B, ", text)
        self.assertNotIn("Applied to Odoo.", text)

    def test_later_conflicts_are_printed(self):
        review = self.approved(3)
        review.action_apply()
        self.assertNotIn("changed afterwards", self.text(review))
        work = self.work["103-P"]
        work.write({"date_start": self.at("14:00"), "date_finished": self.at("14:30")})
        text = self.text(review)
        self.assertIn("The schedule in Odoo changed afterwards:", text)
        self.assertIn("NB/103 - Pack was rescheduled in Odoo.", text)

    def test_arabic_handover_is_translated_and_keeps_names_and_times(self):
        self.env["res.lang"]._activate_lang("ar_001")
        self.env["ir.module.module"]._load_module_terms(["shift_rescue"], ["ar_001"])
        review = self.approved(3)
        review.action_apply()
        self.viewer.lang = "ar_001"
        viewer = self.viewer.with_context(lang="ar_001")
        content, _kind = self.report(viewer).with_context(
            lang="ar_001")._render_qweb_html(REPORT, review.ids)
        text = " ".join(html.fromstring(content).text_content().split())
        for expected in ("تسليم خطة الاستعادة", "تم التطبيق في Odoo.", "NB/103", "Binding B",
                         "10:00", "11:00", self.supervisor.name):
            self.assertIn(expected, text)
        text = text.replace(self.env.company.name, "")  # "My Company" is a name, not a label.
        for english in ("Recovery handover", "Original slot", "Not applied", "Planned finish",
                        "Same slot", "On time", "Company"):
            self.assertNotIn(english, text)

    def test_ordinary_manufacturing_user_is_refused(self):
        scenario = self.scenario()
        with self.assertRaises(AccessError):
            self.report(self.operator)._render_qweb_html(REPORT, scenario.ids)
        with self.assertRaises(AccessError):
            self.report(self.operator).with_context(
                force_report_rendering=True)._render_qweb_pdf(REPORT, scenario.ids)
        self.assertNotIn(self.env.ref("shift_rescue.group_viewer"), self.operator.all_group_ids)

    def test_action_is_limited_to_viewers(self):
        action = self.env.ref(REPORT)
        self.assertEqual(action.group_ids, self.env.ref("shift_rescue.group_viewer"))
        bindings = self.env["ir.actions.actions"].with_user(self.operator).get_bindings(
            "shift.rescue.scenario")
        self.assertNotIn(action.id, [row["id"] for row in bindings.get("report", [])])

    def test_other_company_is_refused(self):
        company, _case = self.second_company()
        outsider = new_test_user(self.env, "t_outside", "shift_rescue.group_viewer",
                                 company_id=company.id, company_ids=[Command.set(company.ids)])
        scenario = self.scenario()
        with self.assertRaises(AccessError):
            self.report(outsider)._render_qweb_html(REPORT, scenario.ids)

    def test_reference_case_prints_on_one_page(self):
        review = self.approved(3)
        review.action_apply()
        document = self.pdf(review)
        self.assertEqual(len(document.pages), 1)
        text = document.pages[0].extract_text()
        self.assertIn(review.name, text)
        self.assertIn("Applied to Odoo", text)
        width, height = (float(size) for size in document.pages[0].mediabox[2:])
        self.assertAlmostEqual(width, 595, delta=2)
        self.assertAlmostEqual(height, 842, delta=2)

    def test_long_plan_repeats_its_header_and_keeps_every_row(self):
        names = self._add_orders(12)
        scenario = self.scenario()
        scenario.write({"horizon_end": self.at("12:00") + timedelta(days=7)})
        works = self.env["mrp.workorder"].search([("production_id.name", "in", names)])
        scenario.write({"line_ids": [Command.create({"workorder_id": work.id}) for work in works]})
        self.assertEqual(len(scenario.line_ids), 30)
        document = self.pdf(scenario)
        self.assertGreater(len(document.pages), 1)
        pages = [" ".join(page.extract_text().split()) for page in document.pages]
        for page in pages[1:]:
            self.assertIn("Original slot", page)
        joined = " ".join(pages)
        for name in names:
            self.assertGreaterEqual(joined.count(name), 2, name)

    def _add_orders(self, count):
        """Two-operation orders on later days, with names that need wrapping."""
        bom = self.case.orders["103"].bom_id
        names = []
        for index in range(count):
            name = f"LONG/{index:02d}/customer-reference-with-many-characters"
            start = self.at("08:00") + timedelta(days=1 + index // 4, hours=index % 4)
            order = self.env["mrp.production"].create({
                "name": name, "product_id": bom.product_tmpl_id.product_variant_id.id,
                "bom_id": bom.id, "product_qty": 100, "date_start": start,
                "date_deadline": start + timedelta(hours=4)})
            order.action_confirm()
            for offset, work in enumerate(order.workorder_ids.sorted("sequence")):
                begin = start + timedelta(minutes=60 * offset)
                minutes = 60 if not offset else 30
                work.write({"date_start": begin, "duration_expected": minutes,
                            "date_finished": begin + timedelta(minutes=minutes)})
            names.append(name)
        return names
