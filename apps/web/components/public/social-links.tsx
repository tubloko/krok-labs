import { cn } from "@/lib/utils";

export const SOCIAL_LINKS = [
  { href: "https://x.com/RuslanS86383", label: "X" },
  { href: "https://github.com/tubloko", label: "GitHub" },
] as const;

export function SocialLinks({ className }: { className?: string }) {
  return (
    <ul className={cn("flex items-center gap-3", className)}>
      {SOCIAL_LINKS.map((link) => (
        <li key={link.href}>
          <a
            href={link.href}
            target="_blank"
            rel="noopener noreferrer"
            className="text-ink-3 hover:text-ink text-xs"
          >
            {link.label}
          </a>
        </li>
      ))}
    </ul>
  );
}
