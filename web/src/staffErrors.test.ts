import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { staffFieldFor } from "./staffErrors";

describe("where a staff error belongs on the form", () => {
  test("a duplicate email is shown under the email field", () => {
    assert.equal(staffFieldFor("That email already has a SoloBiz account. Use a different email for this staff member."), "email");
  });

  test("a weak password is shown under the password field", () => {
    assert.equal(staffFieldFor("The password must be at least 8 characters and include a letter and a number."), "password");
  });

  test("anything else is shown at the top of the form", () => {
    assert.equal(staffFieldFor("Choose a role."), "general");
    assert.equal(staffFieldFor("Could not create the account. Please try again."), "general");
  });
});
