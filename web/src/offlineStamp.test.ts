import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { dayStamp, nowStamp, todayIso } from "./offline";
import { monthNow } from "./month";

// 2026-12-04 23:30 UTC is 00:30 on 5 December in Lagos (UTC+1, no daylight saving).
const LAGOS_MIDNIGHT = new Date("2026-12-04T23:30:00Z");

describe("business stamps follow the Lagos clock, whatever the device's zone", () => {
  test("the day is the Lagos day", () => {
    assert.equal(todayIso(LAGOS_MIDNIGHT), "2026-12-05");
  });

  test("the stored stamp shows the Lagos time, matching the server", () => {
    assert.equal(nowStamp(LAGOS_MIDNIGHT), "2026-12-05 12:30 AM");
  });

  test("a chosen day keeps the Lagos clock time", () => {
    assert.equal(dayStamp("2026-12-01", LAGOS_MIDNIGHT), "2026-12-01 12:30 AM");
  });

  test("the current month is the Lagos month", () => {
    assert.equal(monthNow(LAGOS_MIDNIGHT), "2026-12");
  });

  test("the afternoon is PM on the same Lagos day", () => {
    assert.equal(nowStamp(new Date("2026-12-05T13:05:00Z")), "2026-12-05 02:05 PM");
  });
});
