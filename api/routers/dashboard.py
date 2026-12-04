"""Dashboard summary: the figures behind the KPI cards and daily check-in.

Month figures are for one calendar month, chosen by the client or defaulted by the server, and
are counted on each record's business date (entry_date), never on the time it was saved."""

import calendar
import logging
import re
from datetime import date

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from server.database import get_db

from .. import ledger
from ..deps import require_user
from ..money import naira_text
from ..record_rules import business_now

router = APIRouter(prefix="/api")

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def month_label(ym):
    """'2026-11' -> 'November 2026'."""
    year, month = ym.split("-")
    return f"{calendar.month_name[int(month)]} {year}"


def shift_month(ym, delta):
    """'2026-01' shifted by -1 -> '2025-12'."""
    year, month = (int(x) for x in ym.split("-"))
    index = year * 12 + (month - 1) + delta
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def compare_note(current, previous, noun, selected, previous_month, current_month):
    """The note under a figure, comparing it with the month before the one shown.

    A percentage is shown only when both months have a value. Otherwise the note says what is
    missing, so a zero this month never reads as '-100%'."""
    prev_name = calendar.month_name[int(previous_month[5:7])]
    is_current = selected == current_month
    where = "this month" if is_current else month_label(selected)
    if current == 0:
        if previous > 0:
            if is_current:
                return f"Nothing recorded yet this month (₦{previous:,.0f} last month)"
            return f"Nothing recorded in {where} (₦{previous:,.0f} in {prev_name})"
        return f"Nothing recorded yet this month" if is_current else f"Nothing recorded in {where}"
    if previous == 0:
        return f"No {noun} in {prev_name} to compare"
    change = round((current - previous) / previous * 100)
    if change == 0:
        return f"No change vs {prev_name}"
    arrow = "▲" if change > 0 else "▼"
    return f"{arrow} {abs(change)}% vs {prev_name}"


def margin_note(income, expenses, net):
    if net < 0 and income == 0:
        return "No income recorded"
    if net < 0:
        return "Spending is above income"
    if income > 0:
        return f"{round(net / income * 100)}% margin"
    return "No income yet"


def _sum(db, sql, params):
    row = db.execute(sql, params).fetchone()
    return float(row["total"] or 0) if row else 0.0


def months_with_data(db, user_id):
    """Every month that has a sale, expense or money in, newest first."""
    rows = db.execute(
        """SELECT DISTINCT SUBSTR(entry_date, 1, 7) AS ym FROM (
               SELECT entry_date FROM income WHERE user_id = ?
               UNION ALL SELECT entry_date FROM expenses WHERE user_id = ?
               UNION ALL SELECT entry_date FROM money_in WHERE user_id = ?
               UNION ALL SELECT payment_date AS entry_date FROM sale_payments WHERE user_id = ?
           ) AS records WHERE entry_date IS NOT NULL""",
        (user_id, user_id, user_id, user_id),
    ).fetchall()
    return sorted({r["ym"] for r in rows if r["ym"]}, reverse=True)


def _error(message, status=400):
    return JSONResponse({"status": "error", "message": message}, status_code=status)


@router.get("/dashboard")
def dashboard(month: str | None = Query(None), user_id: str = Depends(require_user)):
    now = business_now()  # the business day, in Lagos
    today = now.strftime("%Y-%m-%d")
    current = now.strftime("%Y-%m")
    if month is not None:
        if not MONTH_RE.match(month):
            return _error("Choose a month in the form YYYY-MM.")
        if month > current:
            return _error("You can't choose a month after this one.")
    unpaid = (
        "CASE WHEN COALESCE(total_value, 0) > COALESCE(amount_paid, 0) "
        "THEN COALESCE(total_value, 0) - COALESCE(amount_paid, 0) ELSE 0 END"
    )
    try:
        with get_db() as db:
            user = db.execute("SELECT email, first_name FROM users WHERE id = ?", (user_id,)).fetchone()
            name = "Entrepreneur"
            if user and user["email"]:
                name = (user["first_name"] or user["email"].split("@")[0]).capitalize()
            total_sales = _sum(db, "SELECT COALESCE(SUM(amount_paid), 0) AS total FROM income WHERE user_id = ?", (user_id,))
            total_expenses = _sum(db, "SELECT COALESCE(SUM(amount), 0) AS total FROM expenses WHERE user_id = ?", (user_id,))
            outstanding = _sum(db, f"SELECT COALESCE(SUM({unpaid}), 0) AS total FROM income WHERE user_id = ?", (user_id,))
            outstanding_count = int(_sum(
                db,
                "SELECT COUNT(CASE WHEN COALESCE(total_value, 0) > COALESCE(amount_paid, 0) THEN 1 END) AS total "
                "FROM income WHERE user_id = ?",
                (user_id,),
            ))
            income_sql = "SELECT COALESCE(SUM(amount_paid), 0) AS total FROM income WHERE user_id = ? AND entry_date LIKE ?"
            expense_sql = "SELECT COALESCE(SUM(amount), 0) AS total FROM expenses WHERE user_id = ? AND entry_date LIKE ?"
            today_collected = _sum(db, income_sql, (user_id, today + "%"))
            today_expenses = _sum(db, expense_sql, (user_id, today + "%"))

            # The month shown: the one asked for, or by default this month, or the latest month with
            # data when this month is still empty.
            all_months = [m for m in months_with_data(db, user_id) if m <= current]
            notice = None
            if month is not None:
                selected = month
            else:
                selected = current
                if current not in all_months and all_months:
                    selected = all_months[0]
                    notice = {
                        "current_month": current,
                        "shown_month": selected,
                        "message": f"No records in {month_label(current)} yet. Showing {month_label(selected)}.",
                    }
            previous = shift_month(selected, -1)

            month_income = _sum(db, income_sql, (user_id, selected + "%"))
            month_expenses = _sum(db, expense_sql, (user_id, selected + "%"))
            month_money_in = _sum(
                db,
                "SELECT COALESCE(SUM(amount), 0) AS total FROM money_in WHERE user_id = ? AND entry_date LIKE ? AND kind != 'Transfer'",
                (user_id, selected + "%"),
            )
            # Sales payments actually received in the month, by the date each payment was made.
            payments_received = _sum(
                db,
                "SELECT COALESCE(SUM(amount_kobo), 0) AS total FROM sale_payments WHERE user_id = ? AND payment_date LIKE ?",
                (user_id, selected + "%"),
            ) / 100.0
            prev_income = _sum(db, income_sql, (user_id, previous + "%"))
            prev_expenses = _sum(db, expense_sql, (user_id, previous + "%"))
            # Each active account other than the default: its balance at the end of the month shown.
            month_end = ledger.month_bounds(date(int(selected[:4]), int(selected[5:7]), 1))[1]
            account_balances = []
            for row in db.execute(
                "SELECT * FROM accounts WHERE user_id = ? AND archived = 0 AND is_default = 0 ORDER BY name, id",
                (user_id,),
            ).fetchall():
                kobo = ledger.balance_on(db, user_id, row, month_end.isoformat())
                account_balances.append({
                    "id": row["id"], "name": row["name"], "as_of": month_end.isoformat(),
                    "balance": kobo / 100.0, "balance_text": naira_text(kobo),
                })
            low_stock = [
                {"item_name": r["item_name"], "stock": int(r["stock"] or 0), "threshold": int(r["low_stock_threshold"])}
                for r in db.execute(
                    "SELECT item_name, stock, COALESCE(low_stock_threshold, 3) AS low_stock_threshold "
                    "FROM inventory_presets WHERE user_id = ? AND track_stock = 1 "
                    "AND COALESCE(stock, 0) <= COALESCE(low_stock_threshold, 3) ORDER BY stock ASC, item_name ASC",
                    (user_id,),
                ).fetchall()
            ]
    except Exception:
        logging.exception("Dashboard data fetch failed for user %s", user_id)
        raise
    month_net = month_income - month_expenses
    # Cash: what came in and went out. Money in is cash but not a sale, so it is not in profit.
    # Net cash movement: sales payments received + Money In (not transfers) - expenses paid, for the month.
    # Profit keeps its own formula (sales collected by sale date - expenses).
    net_cash_movement = payments_received + month_money_in - month_expenses
    cash = {
        "month": selected,
        "payments_received": payments_received,
        "sales_collected": month_income,
        "money_in": month_money_in,
        "expenses": month_expenses,
        "profit": month_net,
        "net_cash_movement": net_cash_movement,
        "cash_balance": net_cash_movement,  # kept for existing clients; same figure
    }
    return {
        "status": "success",
        "username": name,
        "today": today,
        "current_month": current,
        "selected_month": selected,
        "months_with_data": all_months,
        "notice": notice,
        "total_sales": total_sales,
        "total_expenses": total_expenses,
        "net_profit": total_sales - total_expenses,
        "total_outstanding": outstanding,
        "outstanding_sale_count": outstanding_count,
        "month_income": month_income,
        "month_expenses": month_expenses,
        "month_net": month_net,
        "income_note": compare_note(month_income, prev_income, "income", selected, previous, current),
        "expense_note": compare_note(month_expenses, prev_expenses, "expenses", selected, previous, current),
        "net_note": margin_note(month_income, month_expenses, month_net),
        "cash": cash,
        "account_balances": account_balances,
        "today_collected": today_collected,
        "today_expenses": today_expenses,
        "today_net": today_collected - today_expenses,
        "low_stock_items": low_stock,
    }
