import { KeyRound } from "lucide-react";

export function RegisteredPasskeyIcon() {
  return (
    <span className="inline-flex items-center text-team-a" title="Passkey registered">
      <KeyRound className="h-4 w-4" aria-hidden />
      <span className="sr-only">Passkey registered</span>
    </span>
  );
}
