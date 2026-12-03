import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { REMINDER_HOURS, reminderTimeLabel } from "./reminderTime";

describe("daily reminder times", () => {
  test("the four choices are 6 PM to 9 PM", () => {
    assert.deepEqual(REMINDER_HOURS, [18, 19, 20, 21]);
    assert.deepEqual(REMINDER_HOURS.map(reminderTimeLabel), ["6 PM", "7 PM", "8 PM", "9 PM"]);
  });
});
