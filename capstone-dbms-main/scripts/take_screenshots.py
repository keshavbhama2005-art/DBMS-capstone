#!/usr/bin/env python3
"""
Capture the screenshots for the report by driving the REAL running app in a browser.

    python scripts/take_screenshots.py [BASE_URL]        (default http://127.0.0.1:5000)

Needs the app running against a freshly seeded database (scripts/setup_db.sh) and Playwright.
"""
import os
import sys

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5000").rstrip("/")
OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "screenshots")
os.makedirs(OUT, exist_ok=True)


def shot(page, name, full=True):
    page.wait_for_load_state("networkidle")
    page.screenshot(path=os.path.join(OUT, name), full_page=full)
    print("  saved", name)


def login(page, user, pw):
    page.goto(BASE + "/login")
    page.fill("input[name=username]", user)
    page.fill("input[name=password]", pw)
    page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")


with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport={"width": 1280, "height": 820}, device_scale_factor=2,
                              color_scheme="light")
    page = ctx.new_page()

    page.goto(BASE + "/login")
    shot(page, "01_login.png", full=False)

    # ------------------------------------------------------------------ HR
    login(page, "meera.iyer", "Admin@123")
    shot(page, "02_hr_dashboard.png")
    for url, name in [("/hr/employees", "03_hr_employees.png"),
                      ("/hr/employees/4", "04_hr_employee_detail.png"),
                      ("/hr/leaves", "05_hr_leave.png"),
                      ("/hr/payroll", "06_hr_payroll_runs.png"),
                      ("/hr/payroll/2026-10", "07_hr_payroll_register.png"),
                      ("/hr/reports/attendance?month=2026-10", "08_report_monthly_attendance.png"),
                      ("/hr/reports/late?from=2026-08-01&to=2026-10-31", "09_report_late_marks.png")]:
        page.goto(BASE + url)
        shot(page, name)

    # a salary slip: HR opens EMP002's October slip through the report picker
    page.goto(BASE + "/hr/reports/slip?emp_id=2&month=2026-10")
    shot(page, "10_hr_salary_slip.png")

    # a rejected attendance entry shows the database rule, not a stack trace
    page.goto(BASE + "/hr/attendance?date=2026-10-15")
    page.select_option("select[name=emp_id]", label="EMP003 - Priya Sharma")
    page.fill("input[name=att_date]", "2026-10-15")
    page.fill("input[name=check_in]", "09:40")
    page.click("button:has-text('Save entry')")
    shot(page, "11_hr_attendance_rejected_locked_month.png")

    page.goto(BASE + "/hr/audit")
    shot(page, "12_hr_audit.png")

    page.click("button:has-text('Sign out')")

    # ------------------------------------------------------------ EMPLOYEE
    login(page, "priya.sharma", "Welcome@123")
    shot(page, "13_emp_home.png")
    page.goto(BASE + "/me/attendance?month=2026-10")
    shot(page, "14_emp_attendance.png")
    page.goto(BASE + "/me/payslips")
    shot(page, "15_emp_payslips.png")
    page.goto(BASE + "/me/payslips/3")
    shot(page, "16_emp_payslip.png")

    # the same employee probing for HR pages and a colleague's payslip
    page.goto(BASE + "/hr/employees")
    shot(page, "17_emp_denied_hr_page.png", full=False)
    page.goto(BASE + "/me/payslips/1")
    shot(page, "18_emp_denied_other_payslip.png", full=False)

    # dark-mode check of one page
    dark = browser.new_context(viewport={"width": 1280, "height": 820}, device_scale_factor=2, color_scheme="dark")
    dp = dark.new_page()
    login(dp, "meera.iyer", "Admin@123")
    dp.goto(BASE + "/hr/")
    shot(dp, "19_hr_dashboard_dark.png")
    browser.close()
print("done ->", os.path.abspath(OUT))
