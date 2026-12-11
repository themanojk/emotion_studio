import { expect, test } from "vitest";
import { trainingDuration } from "./trainingDuration";

test.each([
  [0, "0 sec"],
  [2.41, "2.4 sec"],
  [59.96, "1 min 0 sec"],
  [2079.82, "34 min 39.8 sec"],
  [5040.71, "1 hr 24 min 0.7 sec"],
  [NaN, "Unavailable"],
])("formats %s seconds as %s", (seconds, expected) => {
  expect(trainingDuration(seconds)).toBe(expected);
});
