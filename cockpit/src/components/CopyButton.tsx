import { Check, Copy } from "lucide-react";
import { useState } from "react";
import { ICON } from "../lib/icon";

export function CopyButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  const copy = () => {
    void navigator.clipboard?.writeText(value).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    });
  };
  return (
    <button type="button" className="ctl ctl-icon h-6 w-6" onClick={copy} aria-label={label} title={copied ? "Copied" : label}>
      {copied ? <Check {...ICON} size={12} className="text-commit" /> : <Copy {...ICON} size={12} />}
    </button>
  );
}
