"""Sales: income records, checkout, payments and offline sync."""

import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import Body, Request

from server import push
from server.database import get_db

from .. import core
from .. import record_rules as rules
from ..compat import JsonRouter, jsonify
from ..deps import current_user_id
from ..payments import paid_kobo, receiving_account, record_sale_payment, remove_sale_payments
from ..money import kobo_from_amount
from ..plans import ALERTS
from ..subscriptions import has_feature, history_cutoff

record_user_activity = core.record_user_activity
router = JsonRouter()



def new_receipt_id():
    """A receipt number no other sale shares: 12 random hex characters (48 bits)."""
    return f"REC-{uuid.uuid4().hex[:12].upper()}"


def free_receipt_id(db, user_id, wanted, checkout_id=None):
    """The receipt number to store. A number the app sent is kept unless another sale of this
    business already uses it (a multi-item checkout shares one number across its own lines);
    then a fresh number is given, so two sales never print the same receipt."""
    wanted = str(wanted or "").strip()
    if wanted:
        clash = db.execute(
            "SELECT 1 FROM income WHERE user_id = ? AND receipt_id = ? AND (checkout_id IS NULL OR checkout_id <> ?) LIMIT 1",
            (user_id, wanted, checkout_id or ""),
        ).fetchone()
        if not clash:
            return wanted
    while True:
        candidate = new_receipt_id()
        if not db.execute("SELECT 1 FROM income WHERE user_id = ? AND receipt_id = ? LIMIT 1", (user_id, candidate)).fetchone():
            return candidate


def bulk_fields(item):
    """Bulk-sale details for an income row; `quantity` is always in units."""
    is_bulk = item.get("sale_type") == "bulk" and item.get("bundle_count")
    return {
        "sale_type": "bulk" if is_bulk else "unit",
        "bundle_count": int(item["bundle_count"]) if is_bulk else None,
        "bundle_size": int(item["bundle_size"]) if is_bulk and item.get("bundle_size") else None,
    }


@router.api_route("/api/income", methods=['GET', 'POST'])
@router.api_route("/add_income", methods=['GET', 'POST'])
def api_income(request: Request, payload: Any = Body(None)):
    user_id = current_user_id(request)
    if not user_id:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    if request.method == "GET":
        with get_db() as db:
            cutoff = history_cutoff(user_id)
            if cutoff:
                rows = db.execute("SELECT * FROM income WHERE user_id = ? AND entry_date >= ? ORDER BY id DESC", (user_id, cutoff)).fetchall()
            else:
                rows = db.execute("SELECT * FROM income WHERE user_id = ? ORDER BY id DESC", (user_id,)).fetchall()
            income_list = []
            for row in rows:
                item = dict(row)
                total_value = float(item.get("total_value") if item.get("total_value") is not None else item.get("amount", 0))
                amount_paid = float(item.get("amount_paid") if item.get("amount_paid") is not None else item.get("amount", 0))
                balance_owed = max(total_value - amount_paid, 0)
                income_list.append({
                    "id": item["id"],
                    "user_id": item["user_id"],
                    "description": item.get("description", ""),
                    "total_value": total_value,
                    "amount_paid": amount_paid,
                    "balance_owed": balance_owed,
                    "customer_name": item.get("customer_name") or "Walk-in Customer",
                    "payment_mode": item.get("payment_mode") or "Cash",
                    "date": item.get("date"),
                    "receipt_id": item.get("receipt_id") or f"REC-{item['id']}",
                    "checkout_id": item.get("checkout_id"),
                    "checkout_line_id": item.get("checkout_line_id"),
                    "inventory_item_id": item.get("inventory_item_id"),
                    "quantity": int(item.get("quantity") or 1),
                    "unit_price": float(item.get("unit_price") or 0),
                    **bulk_fields(item),
                })
        return jsonify({"status": "success", "income": income_list}), 200

    elif request.method == "POST":
        data = payload
        if not isinstance(data, dict):
            data = {}

        entry_day, entry_err = rules.check_entry_date(data.get("entry_date"))
        if entry_err:
            core.log_refused_input(user_id, request.url.path, "sale date " + entry_err)
            return jsonify({"status": "error", "message": f"Choose a valid sale date: {entry_err}."}), 400
        income_date = rules.display_stamp(entry_day)
        receipt_id = str(data.get("receipt_id") or "").strip()
        customer_name = str(data.get("customer_name", "Walk-in Customer")).strip() or "Walk-in Customer"

        description = str(data.get("description", "")).strip()
        if rules.too_long(description, rules.MAX_DESCRIPTION):
            core.log_refused_input(user_id, request.url.path, "description too long")
            return jsonify({"status": "error", "message": "Description must be 200 characters or fewer."}), 400
        if rules.too_long(customer_name, rules.MAX_CUSTOMER_NAME):
            core.log_refused_input(user_id, request.url.path, "customer name too long")
            return jsonify({"status": "error", "message": "Customer name must be 120 characters or fewer."}), 400
        if rules.too_long(receipt_id, rules.MAX_RECEIPT_ID):
            core.log_refused_input(user_id, request.url.path, "receipt number too long")
            return jsonify({"status": "error", "message": "Receipt number must be 64 characters or fewer."}), 400
        payment_mode = rules.payment_mode_or_none(data.get("payment_mode", "Cash"))
        if payment_mode is None:
            core.log_refused_input(user_id, request.url.path, "payment method not allowed")
            return jsonify({"status": "error", "message": "Choose a payment method: Cash, Transfer, POS, Card or Other."}), 400
        try:
            total_value = float(str(data.get("total_value", "0")).replace(',', ''))
            amount_paid = float(str(data.get("amount_paid", "0")).replace(',', ''))
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "Invalid amount format"}), 400

        if (
            not description
            or not math.isfinite(total_value)
            or not math.isfinite(amount_paid)
            or total_value <= 0
            or amount_paid < 0
            or amount_paid > total_value
        ):
            return jsonify({"status": "error", "message": "Description and a valid total value are required"}), 400

        with get_db() as db:
            receipt_id = free_receipt_id(db, user_id, receipt_id)
            cursor = db.execute(
                "INSERT INTO income (user_id, description, total_value, amount_paid, customer_name, payment_mode, date, receipt_id, entry_date, entered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, description, total_value, 0, customer_name, payment_mode, income_date, receipt_id, entry_day, datetime.now(timezone.utc).isoformat())
            )
            record_sale_payment(db, user_id, cursor.lastrowid, amount_paid, entry_day)
            saved_item = {
                "id": cursor.lastrowid,
                "user_id": user_id,
                "description": description,
                "total_value": total_value,
                "amount_paid": amount_paid,
                "customer_name": customer_name,
                "payment_mode": payment_mode,
                "date": income_date,
                "entry_date": entry_day,
                "receipt_id": receipt_id
            }
            record_user_activity(db, user_id, "sale_created", "Recorded a sale")
            db.commit()

        return jsonify({
            "status": "success",
            "message": "Income logged successfully",
            "receipt_id": receipt_id,
            "income": saved_item
        }), 201


@router.api_route("/api/income", methods=['DELETE'])
def reject_income_collection_delete(request: Request, payload: Any = Body(None)):
    user_id = current_user_id(request)
    if not user_id:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401
    return jsonify({"status": "error", "message": "Choose a specific sale to delete."}), 405


@router.api_route("/api/income/{income_id}", methods=['DELETE'])
def api_delete_income(income_id: int, request: Request, payload: Any = Body(None)):
    user_id = current_user_id(request)
    if not user_id:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    try:
        with get_db() as db:
            target = db.execute(
                "SELECT id, checkout_id, receipt_id FROM income WHERE id = ? AND user_id = ?",
                (income_id, user_id)
            ).fetchone()
            if not target:
                return jsonify({"status": "success", "message": "Sale was already deleted.", "deleted_count": 0, "stock": {}}), 200

            target = dict(target)
            checkout_id = target.get("checkout_id")
            if checkout_id:
                deleted_items = db.execute(
                    "DELETE FROM income WHERE user_id = ? AND checkout_id = ? RETURNING id, inventory_item_id, quantity",
                    (user_id, checkout_id)
                ).fetchall()
                remove_sale_payments(db, user_id, [r["id"] for r in deleted_items])
            else:
                deleted_items = db.execute(
                    "DELETE FROM income WHERE id = ? AND user_id = ? RETURNING id, inventory_item_id, quantity",
                    (income_id, user_id)
                ).fetchall()
                remove_sale_payments(db, user_id, [r["id"] for r in deleted_items])

            quantities_by_product = {}
            for deleted_item in deleted_items:
                item = dict(deleted_item)
                inventory_id = item.get("inventory_item_id")
                if inventory_id is not None:
                    quantity = max(int(item.get("quantity") or 1), 1)
                    quantities_by_product[inventory_id] = quantities_by_product.get(inventory_id, 0) + quantity

            restored_stock = {}
            for inventory_id, quantity in quantities_by_product.items():
                db.execute(
                    "UPDATE inventory_presets SET stock = COALESCE(stock, 0) + ? WHERE id = ? AND user_id = ? AND track_stock = 1",
                    (quantity, inventory_id, user_id)
                )
                stock_row = db.execute(
                    "SELECT stock FROM inventory_presets WHERE id = ? AND user_id = ? AND track_stock = 1",
                    (inventory_id, user_id)
                ).fetchone()
                if stock_row:
                    restored_stock[str(inventory_id)] = int(dict(stock_row)["stock"] or 0)

            record_user_activity(db, user_id, "sale_deleted", "Deleted a sale")
            db.commit()

        return jsonify({
            "status": "success",
            "message": "Sale deleted successfully.",
            "receipt_id": target.get("receipt_id"),
            "deleted_count": len(deleted_items),
            "stock": restored_stock
        }), 200
    except Exception as error:
        logging.error("Sale deletion failed for income %s: %s", income_id, error, exc_info=True)
        return jsonify({"status": "error", "message": "Could not delete this sale. Please try again."}), 500


def _existing_checkout(db, user_id, checkout_id):
    """The answer for a checkout that was already saved, or None when it has not been saved yet."""
    existing_rows = db.execute(
        "SELECT * FROM income WHERE user_id = ? AND checkout_id = ? ORDER BY id ASC",
        (user_id, checkout_id)
    ).fetchall()
    if not existing_rows:
        return None
    existing_items = [dict(row) for row in existing_rows]
    existing_stock = {}
    for preset_id in {item.get("inventory_item_id") for item in existing_items if item.get("inventory_item_id") is not None}:
        stock_row = db.execute(
            "SELECT stock FROM inventory_presets WHERE id = ? AND user_id = ?",
            (preset_id, user_id)
        ).fetchone()
        if stock_row:
            existing_stock[str(preset_id)] = int(dict(stock_row)["stock"])
    return jsonify({
        "status": "success", "receipt_id": existing_items[0].get("receipt_id"),
        "items": [{"id": item["id"], "checkout_line_id": item.get("checkout_line_id"), "inventory_item_id": item.get("inventory_item_id"), "quantity": item.get("quantity", 1), "unit_price": float(item.get("unit_price") or 0), "total_value": float(item.get("total_value") or 0), "amount_paid": float(item.get("amount_paid") or 0), **bulk_fields(item)} for item in existing_items],
        "stock": existing_stock
    }), 200


@router.api_route("/api/checkout", methods=['POST'])
def api_checkout(request: Request, payload: Any = Body(None)):
    """Record a multi-item inventory sale and decrement tracked stock atomically."""
    user_id = current_user_id(request)
    if not user_id:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    data = payload or {}
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Checkout details must be a JSON object."}), 400
    checkout_id = str(data.get("checkout_id") or "").strip()
    customer_name = str(data.get("customer_name") or "Walk-in Customer").strip() or "Walk-in Customer"
    if rules.too_long(customer_name, rules.MAX_CUSTOMER_NAME):
        core.log_refused_input(user_id, request.url.path, "customer name too long")
        return jsonify({"status": "error", "message": "Customer name must be 120 characters or fewer."}), 400
    payment_mode = rules.payment_mode_or_none(data.get("payment_mode"))
    if payment_mode is None:
        core.log_refused_input(user_id, request.url.path, "payment method not allowed")
        return jsonify({"status": "error", "message": "Choose a payment method: Cash, Transfer, POS, Card or Other."}), 400
    raw_items = data.get("items")
    if not checkout_id or len(checkout_id) > 120 or not isinstance(raw_items, list) or not raw_items or len(raw_items) > 50:
        return jsonify({"status": "error", "message": "A checkout ID and between 1 and 50 sale items are required."}), 400

    try:
        amount_paid = float(str(data.get("amount_paid", "0")).replace(",", ""))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "Enter a valid payment amount."}), 400
    if not math.isfinite(amount_paid) or amount_paid < 0:
        return jsonify({"status": "error", "message": "Payment must be zero or greater."}), 400
    receiving_raw = data.get("account_id")
    if amount_paid > 0:
        with get_db() as db:
            try:
                receiving_account(db, user_id, receiving_raw)
            except ValueError as err:
                return jsonify({"status": "error", "message": str(err)}), 400

    parsed_items = []
    line_ids = set()
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            return jsonify({"status": "error", "message": "Each cart item must be valid."}), 400
        raw_preset_id = raw.get("inventory_item_id")
        try:
            preset_id_value = float(raw_preset_id) if raw_preset_id not in (None, "") else None
            quantity_value = float(raw.get("quantity"))
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "Each item needs a valid product and whole-number quantity."}), 400
        if preset_id_value is not None and (not math.isfinite(preset_id_value) or not preset_id_value.is_integer()):
            return jsonify({"status": "error", "message": "Inventory product IDs must be whole numbers."}), 400
        preset_id = int(preset_id_value) if preset_id_value is not None else None
        if not math.isfinite(quantity_value) or not quantity_value.is_integer():
            return jsonify({"status": "error", "message": "Item quantities must be whole numbers."}), 400
        quantity = int(quantity_value)
        if (preset_id is not None and preset_id <= 0) or quantity <= 0 or quantity > 10000:
            return jsonify({"status": "error", "message": "Product quantity must be between 1 and 10,000."}), 400
        # A line is only sold at the bulk price when the seller explicitly marks
        # it as bulk; `quantity` then counts bundles rather than pieces.
        sale_type = str(raw.get("sale_type") or "unit").strip().lower()
        if sale_type not in ("unit", "bulk"):
            return jsonify({"status": "error", "message": "Sale type must be unit or bulk."}), 400
        if sale_type == "bulk" and preset_id is None:
            return jsonify({"status": "error", "message": "Bulk sale is only available for inventory products with a bulk price."}), 400
        item_name = str(raw.get("item_name") or raw.get("description") or "").strip()
        if preset_id is None and (not item_name or len(item_name) > 120):
            return jsonify({"status": "error", "message": "A custom cart item needs a name no longer than 120 characters."}), 400
        line_id = str(raw.get("checkout_line_id") or f"line-{index + 1}").strip()
        if not line_id or len(line_id) > 120 or line_id in line_ids:
            return jsonify({"status": "error", "message": "Sale line identifiers must be unique and no longer than 120 characters."}), 400
        line_ids.add(line_id)
        try:
            requested_price = raw.get("unit_price")
            requested_price = float(str(requested_price).replace(",", "")) if requested_price is not None else None
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": "Product price is invalid."}), 400
        if requested_price is not None and (not math.isfinite(requested_price) or requested_price <= 0):
            return jsonify({"status": "error", "message": "Product price must be greater than zero."}), 400
        if preset_id is None and requested_price is None:
            return jsonify({"status": "error", "message": "A custom cart item needs a unit price."}), 400
        parsed_items.append({"preset_id": preset_id, "quantity": quantity, "line_id": line_id, "requested_price": requested_price, "item_name": item_name, "sale_type": sale_type})

    entry_day, entry_err = rules.check_entry_date(data.get("entry_date"))
    if entry_err:
        core.log_refused_input(user_id, request.url.path, "sale date " + entry_err)
        return jsonify({"status": "error", "message": f"Choose a valid sale date: {entry_err}."}), 400
    sale_date = rules.display_stamp(entry_day)
    receipt_id = str(data.get("receipt_id") or f"REC-{checkout_id[:12].upper()}").strip()
    if rules.too_long(receipt_id, rules.MAX_RECEIPT_ID):
        core.log_refused_input(user_id, request.url.path, "receipt number too long")
        return jsonify({"status": "error", "message": "Receipt number must be 64 characters or fewer."}), 400
    try:
        with get_db() as db:
            existing = _existing_checkout(db, user_id, checkout_id)
            if existing is not None:
                return existing

            receipt_id = free_receipt_id(db, user_id, receipt_id, checkout_id)
            lines = []
            units_by_product = {}
            products_by_id = {}
            for item in parsed_items:
                if item["preset_id"] is None:
                    price = item["requested_price"]
                    lines.append({**item, "name": item["item_name"], "units": item["quantity"],
                                  "line_total": price * item["quantity"], "track_stock": False,
                                  "bundle_count": None, "bundle_size": None})
                    continue
                row = db.execute(
                    "SELECT id, item_name, price, stock, track_stock, bulk_quantity, bulk_price, "
                    "COALESCE(low_stock_threshold, 3) AS low_stock_threshold "
                    "FROM inventory_presets WHERE id = ? AND user_id = ?",
                    (item["preset_id"], user_id)
                ).fetchone()
                if not row:
                    raise ValueError("A product in this cart no longer exists. Refresh inventory and try again.")
                product = dict(row)
                products_by_id[product["id"]] = product
                if item["sale_type"] == "bulk":
                    bundle_size = int(product.get("bulk_quantity") or 0)
                    if bundle_size < 2 or product.get("bulk_price") is None:
                        raise ValueError(f"{product['item_name']} has no bulk price. Refresh inventory and try again.")
                    # Inventory products are always sold at the price the owner set. The app's
                    # price is ignored so a sale cannot be recorded at a lower price.
                    bundle_price = float(product["bulk_price"])
                    if not math.isfinite(bundle_price) or bundle_price <= 0:
                        raise ValueError(f"{product['item_name']} has an invalid bulk price.")
                    units = item["quantity"] * bundle_size
                    line_total = bundle_price * item["quantity"]
                    bundle_count = item["quantity"]
                else:
                    unit_price = float(product["price"])
                    if not math.isfinite(unit_price) or unit_price <= 0:
                        raise ValueError(f"{product['item_name']} has an invalid price.")
                    units = item["quantity"]
                    line_total = unit_price * units
                    bundle_size = bundle_count = None
                units_by_product[item["preset_id"]] = units_by_product.get(item["preset_id"], 0) + units
                if bool(product.get("track_stock")) and int(product.get("stock") or 0) < units_by_product[item["preset_id"]]:
                    raise ValueError(f"Not enough stock for {product['item_name']}. Available: {int(product.get('stock') or 0)}.")
                lines.append({**item, "name": product["item_name"], "units": units, "line_total": line_total,
                              "track_stock": bool(product.get("track_stock")),
                              "bundle_count": bundle_count, "bundle_size": bundle_size})

            grand_total = sum(line["line_total"] for line in lines)
            if not math.isfinite(grand_total) or grand_total <= 0 or amount_paid > grand_total:
                raise ValueError("Amount paid cannot exceed the cart total.")

            quantities_by_product = {}
            for line in lines:
                if line["track_stock"]:
                    quantities_by_product[line["preset_id"]] = quantities_by_product.get(line["preset_id"], 0) + line["units"]
            updated_stock = {}
            for preset_id, quantity in quantities_by_product.items():
                update = db.execute(
                    "UPDATE inventory_presets SET stock = stock - ? WHERE id = ? AND user_id = ? AND track_stock = 1 AND stock >= ?",
                    (quantity, preset_id, user_id, quantity)
                )
                if update.rowcount != 1:
                    raise ValueError("Inventory changed while saving this sale. Refresh stock and try again.")
                stock_row = db.execute("SELECT stock FROM inventory_presets WHERE id = ? AND user_id = ?", (preset_id, user_id)).fetchone()
                updated_stock[str(preset_id)] = int(dict(stock_row)["stock"])

            remaining_paid = amount_paid
            saved_items = []
            for line in lines:
                line_total = line["line_total"]
                line_paid = min(remaining_paid, line_total)
                remaining_paid -= line_paid
                # `quantity` is stored in units so stock is restored correctly
                # when a sale is deleted; bulk lines also keep their bundle count.
                unit_price = line_total / line["units"]
                cursor = db.execute(
                    """INSERT INTO income (
                        user_id, description, total_value, amount_paid, customer_name, payment_mode, date,
                        receipt_id, checkout_id, checkout_line_id, inventory_item_id, quantity, unit_price,
                        sale_type, bundle_count, bundle_size, entry_date, entered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, line["name"], line_total, 0, customer_name, payment_mode, sale_date,
                     receipt_id, checkout_id, line["line_id"], line["preset_id"], line["units"], unit_price,
                     line["sale_type"], line["bundle_count"], line["bundle_size"], entry_day,
                     datetime.now(timezone.utc).isoformat())
                )
                record_sale_payment(db, user_id, cursor.lastrowid, line_paid, entry_day, account_id=receiving_raw)
                saved_items.append({
                    "id": cursor.lastrowid, "checkout_line_id": line["line_id"], "inventory_item_id": line["preset_id"],
                    "description": line["name"], "quantity": line["units"], "unit_price": unit_price,
                    "total_value": line_total, "amount_paid": line_paid, "customer_name": customer_name,
                    "payment_mode": payment_mode, "date": sale_date, "entry_date": entry_day, "receipt_id": receipt_id, "checkout_id": checkout_id,
                    "sale_type": line["sale_type"], "bundle_count": line["bundle_count"], "bundle_size": line["bundle_size"],
                })
            record_user_activity(db, user_id, "sale_created", f"Recorded a sale with {len(saved_items)} item(s)")
            db.commit()
    except ValueError as error:
        return jsonify({"status": "error", "message": str(error)}), 409
    except Exception as error:
        # A double tap or a second device saved this checkout at the same moment: the unique index refused
        # the second copy. The transaction was rolled back, so stock was not taken twice; answer with the saved one.
        if not core.is_unique_violation(error):
            raise
        with get_db() as db:
            existing = _existing_checkout(db, user_id, checkout_id)
        if existing is None:
            raise
        return existing

    # Push a notification for every product this sale made low or sold out.
    if has_feature(user_id, ALERTS):
        push.send_to_user(user_id, push.low_stock_notifications(
            {
                "id": preset_id,
                "item_name": products_by_id[int(preset_id)]["item_name"],
                "before": int(products_by_id[int(preset_id)]["stock"] or 0),
                "after": stock,
                "threshold": products_by_id[int(preset_id)]["low_stock_threshold"],
            }
            for preset_id, stock in updated_stock.items()
        ))

    return jsonify({"status": "success", "message": "Sale recorded successfully.", "receipt_id": receipt_id, "items": saved_items, "stock": updated_stock}), 201


@router.api_route("/update_payment/{receipt_id}", methods=['POST'])
def update_payment(receipt_id: int, request: Request, payload: Any = Body(None)):
    """Record a payment against a sale. It is one dated payment row on the default account. It can
    never be more than what is still owed: the amount actually recorded is returned."""
    user_id = current_user_id(request)
    if not user_id:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    data = payload if isinstance(payload, dict) else {}

    payment_amount_raw = str(data.get('payment_amount') or data.get('amount_paid') or '').strip()
    try:
        payment_amount = float(payment_amount_raw)
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "Please enter a valid payment amount."}), 400

    if not math.isfinite(payment_amount) or payment_amount <= 0:
        return jsonify({"status": "error", "message": "Payment must be greater than zero."}), 400

    payment_day, day_error = rules.check_entry_date(data.get("payment_date"))
    if day_error:
        return jsonify({"status": "error", "message": f"Choose a valid payment date: {day_error}."}), 400

    receiving_raw = data.get("account_id")
    with get_db() as db:
        row = db.execute("SELECT * FROM income WHERE id = ? AND user_id = ?", (receipt_id, user_id)).fetchone()
        if not row:
            return jsonify({"status": "error", "message": "Receipt not found."}), 404
        try:
            receiving_account(db, user_id, receiving_raw)
        except ValueError as err:
            return jsonify({"status": "error", "message": str(err)}), 400

        item = dict(row)
        total_kobo = kobo_from_amount(item.get("total_value") if item.get("total_value") is not None else item.get("amount", 0))
        paid_before = paid_kobo(db, user_id, receipt_id)
        owed_kobo = max(total_kobo - paid_before, 0)
        applied_kobo = min(kobo_from_amount(payment_amount), owed_kobo)
        recorded = record_sale_payment(db, user_id, receipt_id, applied_kobo / 100.0, payment_day, account_id=receiving_raw) if applied_kobo else 0
        if recorded:
            record_user_activity(db, user_id, "sale_payment_updated", "Recorded a payment against a sale")
        db.commit()

    paid_now = paid_before + recorded
    return jsonify({
        "status": "success",
        "message": "Payment added successfully." if recorded else "This sale is already fully paid.",
        "applied_amount": recorded / 100.0,
        "updated_amount_paid": paid_now / 100.0,
        "balance_owed": max(total_kobo - paid_now, 0) / 100.0,
    }), 200


def _rejected_sale(index, sale, reason):
    """One skipped sale in a sync: where it was in the batch, its receipt number, and a plain reason."""
    receipt = str((sale or {}).get("receipt_id") or "").strip()[:64] if isinstance(sale, dict) else ""
    return {"index": index, "receipt_id": receipt, "reason": reason}


@router.api_route("/api/sync-sales", methods=['POST'])
def sync_sales(request: Request, payload: Any = Body(None)):
    user_id = current_user_id(request)
    if not user_id:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    data = payload or {}
    sales_array = data.get("sales", [])

    if not sales_array or not isinstance(sales_array, list):
        return jsonify({"status": "success", "success": True, "message": "No sales to sync", "count": 0}), 200
    if len(sales_array) > rules.MAX_SYNC_SALES:
        return jsonify({"status": "error", "message": f"Sync at most {rules.MAX_SYNC_SALES} sales at a time."}), 400

    saved_items = []
    rejected = []
    with get_db() as db:
        for index, sale in enumerate(sales_array):
            if not isinstance(sale, dict):
                rejected.append(_rejected_sale(index, None, "The sale is not in the right form."))
                continue

            description = str(sale.get("description") or sale.get("item_sold") or sale.get("item") or "").strip()
            try:
                total_value = float(str(sale.get("total_value", sale.get("amount", 0))).replace(",", ""))
                amount_paid = float(str(sale.get("amount_paid", sale.get("amount", 0))).replace(",", ""))
            except (TypeError, ValueError):
                rejected.append(_rejected_sale(index, sale, "The total or the amount paid is not a number."))
                continue
            payment_mode = rules.payment_mode_or_none(sale.get("payment_mode", "Cash"))
            customer_name = str(sale.get("customer_name") or "Walk-in Customer").strip() or "Walk-in Customer"
            # The business day: the explicit entry_date, else the day in the sale's own date, else today.
            own_day = str(sale.get("date") or "")[:10]
            # A sale recorded offline is never dropped: a date that is not allowed falls back to today.
            entry_day, entry_err = rules.check_entry_date(sale.get("entry_date") or (own_day if rules.entry_day_or_none(own_day) else None))
            if entry_err:
                entry_day, _ = rules.check_entry_date(None)
            sale_date = rules.display_stamp(entry_day)
            receipt_id = str(sale.get("receipt_id") or "").strip()
            if payment_mode is None:
                rejected.append(_rejected_sale(index, sale, "Choose a payment method: Cash, Transfer, POS, Card or Other."))
                continue
            if rules.too_long(description, rules.MAX_DESCRIPTION):
                rejected.append(_rejected_sale(index, sale, "The item name is longer than 200 characters."))
                continue
            if rules.too_long(customer_name, rules.MAX_CUSTOMER_NAME):
                rejected.append(_rejected_sale(index, sale, "The customer name is longer than 120 characters."))
                continue
            if rules.too_long(receipt_id, rules.MAX_RECEIPT_ID):
                rejected.append(_rejected_sale(index, sale, "The receipt number is longer than 64 characters."))
                continue

            if not description:
                rejected.append(_rejected_sale(index, sale, "The sale has no item name."))
                continue
            if not math.isfinite(total_value) or not math.isfinite(amount_paid):
                rejected.append(_rejected_sale(index, sale, "The total or the amount paid is not a real amount."))
                continue
            if total_value <= 0:
                rejected.append(_rejected_sale(index, sale, "The total must be greater than zero."))
                continue
            if amount_paid < 0:
                rejected.append(_rejected_sale(index, sale, "The amount paid cannot be negative."))
                continue
            if amount_paid > total_value:
                rejected.append(_rejected_sale(index, sale, "The amount paid is more than the total."))
                continue

            receipt_id = free_receipt_id(db, user_id, receipt_id)
            cursor = db.execute(
                """INSERT INTO income (
                    user_id, description, total_value, amount_paid, customer_name, payment_mode, date, receipt_id,
                    entry_date, entered_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, description, total_value, 0, customer_name, payment_mode, sale_date, receipt_id,
                 entry_day, datetime.now(timezone.utc).isoformat())
            )
            record_sale_payment(db, user_id, cursor.lastrowid, amount_paid, entry_day)
            saved_items.append({
                "id": cursor.lastrowid, "user_id": user_id,
                "description": description, "total_value": total_value, "amount_paid": amount_paid,
                "customer_name": customer_name, "payment_mode": payment_mode,
                "date": sale_date, "entry_date": entry_day, "receipt_id": receipt_id
            })
        if saved_items:
            record_user_activity(db, user_id, "sale_created", f"Synced {len(saved_items)} sale item(s)")
        db.commit()

    # A sale that could not be saved is listed with its reason, so the app can show it; the valid ones are saved.
    return jsonify({
        "status": "success",
        "success": True,
        "message": f"Successfully synced {len(saved_items)} sales",
        "count": len(saved_items),
        "items": saved_items,
        "rejected": rejected,
    }), 200
