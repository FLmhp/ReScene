import type { ReactNode } from "react";
import { View } from "react-native";

import { useAppearance } from "../appearance";
import { radii, spacing } from "../theme";
import { Button, ScaledText as Text, Sheet, useTextStyles } from "../ui";

export function AdminConfirmSheet({
  title,
  consequences,
  actionLabel,
  busy,
  disabled,
  children,
  destructive,
  onCancel,
  onConfirm,
}: {
  title: string;
  consequences: string[];
  actionLabel: string;
  busy?: boolean;
  disabled?: boolean;
  children?: ReactNode;
  destructive?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const { theme } = useAppearance();
  const textStyles = useTextStyles();
  return (
    <Sheet
      footer={<View style={{ flexDirection: "row", gap: spacing.sm }}>
        <View style={{ flex: 1 }}>
          <Button label="取消" variant="outline" disabled={busy} onPress={onCancel} />
        </View>
        <View style={{ flex: 1 }}>
          <Button
            busy={busy}
            label={actionLabel}
            disabled={busy || disabled}
            onPress={onConfirm}
            variant={destructive ? "danger-outline" : "default"}
          />
        </View>
      </View>}
      onClose={onCancel}
      title={title}
      visible
    >
      <View style={{
        backgroundColor: theme.bgDeep,
        borderColor: theme.divider,
        borderRadius: radii.sm,
        borderWidth: 1,
        gap: spacing.xs,
        padding: spacing.md,
      }}>
        {consequences.map((line, index) => (
          <Text key={index} style={textStyles.body}>• {line}</Text>
        ))}
      </View>
      {children}
    </Sheet>
  );
}
