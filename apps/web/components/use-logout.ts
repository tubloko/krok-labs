"use client";

import { useState } from "react";

export function useLogout() {
  const [pending, setPending] = useState(false);

  async function logout() {
    setPending(true);
    await fetch("/api/logout", { method: "POST" }).catch(() => undefined);
    window.location.assign("/login");
  }

  return { logout, pending };
}
