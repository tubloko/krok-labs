import { notFound } from "next/navigation";
import { LoginForm } from "@/app/login/login-form";
import { isDemoMode } from "@/lib/demo-mode";

export default function LoginPage() {
  if (isDemoMode()) {
    notFound();
  }
  return (
    <main className="flex min-h-screen items-center justify-center px-4">
      <div className="w-full max-w-sm space-y-6">
        <div className="space-y-1">
          <h1 className="text-lg font-semibold tracking-tight">Krok Labs</h1>
          <p className="text-muted-foreground text-sm">Enter the dashboard password.</p>
        </div>
        <LoginForm />
      </div>
    </main>
  );
}
