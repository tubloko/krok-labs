"use client";

import { useState, type FormEvent } from "react";
import { z } from "zod";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { callWebApi } from "@/lib/browser-api";

const loginResponseSchema = z.object({ ok: z.literal(true) });

export function LoginForm() {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      await callWebApi("/api/login", loginResponseSchema, { method: "POST", body: { password } });
      // A full-page load instead of a client-side transition: the dev server's first
      // lazy compile can abort an RSC navigation and leave the form stuck on "Signing in".
      window.location.assign("/dashboard");
    } catch (loginError) {
      setError(loginError instanceof Error ? loginError.message : "sign-in failed");
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <div className="space-y-2">
        <Label htmlFor="password">Password</Label>
        <Input
          id="password"
          type="password"
          autoComplete="current-password"
          autoFocus
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          aria-invalid={error !== null}
        />
      </div>
      {error && <p className="text-negative text-sm">{error}</p>}
      <Button type="submit" className="w-full" disabled={submitting || password === ""}>
        {submitting ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  );
}
