// Supabase Edge Function entry point: POST /functions/v1/send-approved
// All rules live in handler.ts and logic.ts (unit-tested). This file only wires them to the Deno runtime.
import { createClient } from "npm:@supabase/supabase-js@2.120.1";
import { createHandler } from "./handler.ts";

Deno.serve(createHandler({
  env: Deno.env.toObject(),
  createClient,
  fetch: (input: string, init?: RequestInit) => fetch(input, init),
}));
