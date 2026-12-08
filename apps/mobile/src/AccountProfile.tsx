import { explainError, type ResceneClient } from "@rescene/api-client";
import { MAX_AVATAR_BYTES, type User } from "@rescene/schemas";
import * as DocumentPicker from "expo-document-picker";
import { File, Paths } from "expo-file-system";
import { useEffect, useRef, useState } from "react";
import { Image, View } from "react-native";

import { currentQueueOwner, isQueueOwnerCurrent, queueClient } from "./api";
import { Avatar } from "./Avatar";
import { spacing } from "./theme";
import { Button, Card, ErrorText, Field, ScaledText as Text, useConfirm, useTextStyles } from "./ui";

type Preview = { base64: string; mimeType: string };
type Action = "picker" | "username" | "save" | "remove";

export function AccountProfile({ user, onChangeUser, onChangePassword, onSignOut }: {
  user: User;
  onChangeUser: (user: User) => void;
  onChangePassword: () => void;
  onSignOut: () => void;
}) {
  const styles = useTextStyles();
  const confirm = useConfirm();
  const [username, setUsername] = useState(user.username ?? "");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const pending = useRef(false);
  const active = useRef(false);
  useEffect(() => {
    active.current = true;
    setPreview(null);
    return () => { active.current = false; };
  }, [user.id]);
  useEffect(() => { setUsername(user.username ?? ""); }, [user.username]);

  async function run(action: Action, work: (client: ResceneClient, current: () => boolean) => Promise<void>, fallback: string) {
    const owner = currentQueueOwner();
    if (!active.current || pending.current || !owner || owner.id !== user.id) return;
    const current = () => active.current && isQueueOwnerCurrent(owner);
    pending.current = true;
    setBusy(action);
    setError("");
    setNotice("");
    try {
      await work(queueClient(owner), current);
    } catch (reason) {
      if (current()) setError(explainError(reason, reason instanceof Error ? reason.message : fallback));
    } finally {
      pending.current = false;
      if (current()) setBusy(null);
    }
  }

  function pickAvatar() {
    void run("picker", async (_client, current) => {
      const result = await DocumentPicker.getDocumentAsync({
        type: ["image/jpeg", "image/png", "image/webp"], copyToCacheDirectory: true,
      });
      if (result.canceled) return;
      const asset = result.assets[0];
      if (!asset) return;
      const file = new File(asset.uri);
      try {
        if (!current()) return;
        if (!file.exists) throw new Error("无法读取所选图片，请重试。");
        if ((asset.size ?? 0) > MAX_AVATAR_BYTES || file.size > MAX_AVATAR_BYTES) {
          throw new Error("图片超过 1 MiB，请选择更小的图片。");
        }
        const base64 = await file.base64();
        if (current()) setPreview({ base64, mimeType: asset.mimeType ?? "image/jpeg" });
      } finally {
        if (file.uri.startsWith(Paths.cache.uri) && file.exists) file.delete();
      }
    }, "读取图片失败，请重试。");
  }

  function saveUsername() {
    const nextName = username.trim();
    if (!nextName || nextName === user.username) return;
    void run("username", async (client, current) => {
      const updated = await client.updateProfile({ username: nextName });
      if (current() && updated.id === user.id) {
        onChangeUser(updated);
        setNotice("用户名已保存。");
      }
    }, "保存用户名失败，请重试。");
  }

  function changeAvatar(action: "save" | "remove") {
    const image = preview?.base64;
    if (action === "save" && !image) return;
    void run(action, async (client, current) => {
      const updated = image && action === "save" ? await client.setAvatar(image) : await client.removeAvatar();
      if (current() && updated.id === user.id) {
        setPreview(null);
        onChangeUser(updated);
        setNotice(action === "save" ? "头像已保存。" : "头像已移除。");
      }
    }, action === "save" ? "保存头像失败，请重试。" : "移除头像失败，请重试。");
  }

  return (
    <View style={{ width: "100%", maxWidth: 560, alignSelf: "center", gap: spacing.lg }}>
      {error ? <ErrorText>{error}</ErrorText> : null}
      {notice ? <Text accessibilityLiveRegion="polite" style={styles.muted}>{notice}</Text> : null}
      <Card>
        <Text accessibilityRole="header" style={styles.heading}>个人资料</Text>
        <Text style={styles.muted}>头像和用户名会在所有设备同步。</Text>
        {preview ? (
          <View style={{ gap: spacing.xs }}>
            <Image
              accessibilityLabel="头像预览"
              source={{ uri: `data:${preview.mimeType};base64,${preview.base64}` }}
              resizeMode="cover"
              style={{ width: 96, height: 96, borderRadius: 12 }}
            />
            <Text style={styles.muted}>点击「保存头像」后生效。</Text>
          </View>
        ) : <Avatar user={user} size={96} />}
        <Text style={styles.muted}>请选择不超过 1 MiB 的单帧 JPEG、PNG 或 WebP 图片。</Text>
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: spacing.sm }}>
          <Button label={busy === "picker" ? "正在读取…" : "选择头像"} onPress={pickAvatar} disabled={busy !== null} />
          {preview ? (
            <>
              <Button label="保存头像" onPress={() => changeAvatar("save")} disabled={busy !== null} />
              <Button label="取消预览" variant="outline" onPress={() => setPreview(null)} disabled={busy !== null} />
            </>
          ) : user.avatar_revision ? (
            <Button label="移除头像" variant="outline" disabled={busy !== null} onPress={() => {
              void (async () => {
                const confirmed = await confirm({
                  title: "移除头像",
                  message: "确定移除当前头像？移除后将显示姓名首字。",
                  confirmLabel: "移除",
                  destructive: true,
                });
                if (confirmed) changeAvatar("remove");
              })();
            }} />
          ) : null}
        </View>
        <Field label="用户名" value={username} onChangeText={setUsername} onSubmitEditing={saveUsername} returnKeyType="done" />
        <Text style={styles.muted}>3–32 个汉字、英文字母、数字、下划线或连字符。</Text>
        <Button label="保存用户名" onPress={saveUsername} disabled={busy !== null || !username.trim() || username.trim() === user.username} />
      </Card>
      <Card>
        <Text accessibilityRole="header" style={styles.heading}>邮箱</Text>
        <Text style={styles.muted}>用于登录和找回密码，不可在此修改。</Text>
        <Text selectable style={styles.body}>{user.email}</Text>
      </Card>
      <Card>
        <Text accessibilityRole="header" style={styles.heading}>登录与安全</Text>
        <Text style={styles.muted}>修改密码后其他设备上的会话会退出登录。</Text>
        <Button label="修改密码" onPress={onChangePassword} disabled={busy !== null} />
        <Button label="退出登录" onPress={onSignOut} variant="destructive" disabled={busy !== null} />
      </Card>
    </View>
  );
}
