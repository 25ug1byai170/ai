import { useState } from "react";
import { useT } from "../i18n";
import { post } from "../services/api";
import { Icon } from "./Icon";

export function EmergencyStopButton({ active, onDone, compact = false }: { active: boolean; onDone: () => void; compact?: boolean }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const stop = async () => {
    if (!window.confirm(t("safety.emergencyStopConfirm"))) return;
    setBusy(true);
    setError(undefined);
    try {
      await post("/api/v1/control/emergency-stop", { reason: "operator pressed dashboard E-STOP" });
      onDone();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="row">
      {error && <span className="error small">{error}</span>}
      <button className="estop" onClick={stop} disabled={busy} aria-label={t("safety.emergencyStop")} title={t("safety.emergencyStop")}>
        <Icon name="emergency_home" />{active ? (compact ? t("safety.estopOnShort") : t("safety.emergencyStopActive")) : compact ? t("safety.estopShort") : t("safety.emergencyStop")}
      </button>
    </span>
  );
}
