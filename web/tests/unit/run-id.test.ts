import { describe, expect, it } from "vitest";
import { isRunId, shortRunId } from "@/lib/run-id";

describe("run id", () => {
  it("accepts 32 lowercase hex characters", () => {
    expect(isRunId("8c41f0a29b7d4e6f8a1b2c3d4e5f6a7b")).toBe(true);
  });

  it.each([
    "",
    "8c41f0a2",
    "8C41F0A29B7D4E6F8A1B2C3D4E5F6A7B",
    "8c41f0a2-9b7d-4e6f-8a1b-2c3d4e5f6a7b",
    "8c41f0a29b7d4e6f8a1b2c3d4e5f6a7g",
    "8c41f0a29b7d4e6f8a1b2c3d4e5f6a7b0",
    "../8c41f0a29b7d4e6f8a1b2c3d4e5f6a",
    "8c41f0a29b7d4e6f8a1b2c3d4e5f6a7\n",
    " 8c41f0a29b7d4e6f8a1b2c3d4e5f6a7",
  ])("refuses %j", (value) => {
    expect(isRunId(value)).toBe(false);
  });

  it("refuses a value that is not a string", () => {
    expect(isRunId(undefined)).toBe(false);
    expect(isRunId(42)).toBe(false);
  });

  it("shortens to the first 8 characters", () => {
    expect(shortRunId("8c41f0a29b7d4e6f8a1b2c3d4e5f6a7b")).toBe("8c41f0a2");
  });
});
