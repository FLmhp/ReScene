import { ResceneApiError } from "@rescene/api-client";
import { useEffect, useRef, useState } from "react";
import { Pressable, useWindowDimensions, View } from "react-native";

import { authenticate, authenticateWithCode, resetPasswordWithCode, sendEmailCode } from "../api";
import { useAppearance } from "../appearance";
import { useLayout } from "../layout";
import { Button, ErrorText, Field, ScaledText as Text, Screen, useTextStyles } from "../ui";

const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const CODE = /^\d{6}$/;
const RESEND_SECONDS = 60;

export type AuthMode = "login" | "code" | "reset" | "register";

const TITLES: Record<AuthMode, string> = {
  login: "登录",
  code: "验证码登录",
  reset: "重置密码",
  register: "创建账号",
};

const DESCRIPTIONS: Record<AuthMode, string> = {
  login: "登录后可查看项目和重建结果。",
  code: "使用邮箱收到的 6 位验证码登录。",
  reset: "验证邮箱后设置新密码。",
  register: "此邮箱用于登录和找回密码。",
};

type SendPurpose = "login" | "reset";
type AuthError = { mode: AuthMode; text: string };
type CodeHint = { purpose: SendPurpose; email: string; text: string };

function authFailure(reason: unknown, fallback: string): string {
  if (reason instanceof ResceneApiError) {
    if (reason.code === "auth.invalid_code" || reason.status === 401) return "验证码无效或已过期，请重新获取。";
    if (reason.code === "auth.rate_limited" || reason.status === 429) return "操作过于频繁，请稍后再试。";
    return reason.detail || fallback;
  }
  return fallback;
}

function TextAction({ label, onPress, disabled }: { label: string; onPress: () => void; disabled?: boolean }) {
  const { theme } = useAppearance();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      accessibilityState={{ disabled: disabled === true }}
      disabled={disabled}
      hitSlop={8}
      onPress={onPress}
      style={{ minHeight: 44, minWidth: 44, justifyContent: "center" }}
    >
      <Text style={{ color: disabled ? theme.muted : theme.accent, fontSize: 14, lineHeight: 20, fontWeight: "600" }}>
        {label}
      </Text>
    </Pressable>
  );
}

export function LoginScreen({ onSignedIn, notice, mode, onModeChange }: {
  onSignedIn: () => void;
  notice?: string;
  mode: AuthMode;
  onModeChange: (mode: AuthMode) => void;
}) {
  const { theme, scale } = useAppearance();
  const textStyles = useTextStyles();
  const layout = useLayout();
  const { fontScale } = useWindowDimensions();
  const [identifier, setIdentifier] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<AuthError | null>(null);
  const [hint, setHint] = useState<CodeHint | null>(null);
  const [request, setRequest] = useState<AuthMode | "send-code" | null>(null);
  const [cooldown, setCooldown] = useState(0);
  const modeRef = useRef(mode);
  const emailRef = useRef(email.trim().toLowerCase());
  const formEpoch = useRef(0);
  const requestPending = useRef(false);
  const cooldownRef = useRef(0);
  const addressEpoch = useRef(0);

  // The hardware back button may change `mode` while a request is in flight.
  // Bump the form generation so that request cannot write into the new form.
  if (modeRef.current !== mode) {
    modeRef.current = mode;
    formEpoch.current += 1;
  }
  cooldownRef.current = cooldown;

  useEffect(() => {
    setPassword("");
    setCode("");
    setConfirm("");
    setError(null);
    setHint(null);
  }, [mode]);

  useEffect(() => {
    if (cooldown <= 0) return;
    const timer = setTimeout(() => setCooldown((value) => Math.max(0, value - 1)), 1000);
    return () => clearTimeout(timer);
  }, [cooldown]);

  function changeMode(next: AuthMode) {
    if (requestPending.current || next === mode) return;
    setPassword("");
    setCode("");
    setConfirm("");
    setError(null);
    setHint(null);
    onModeChange(next);
  }

  function changeEmail(value: string) {
    const normalized = value.trim().toLowerCase();
    if (normalized !== emailRef.current) addressEpoch.current += 1;
    // Keep the in-flight guard in step with the input before React re-renders.
    emailRef.current = normalized;
    setEmail(value);
    // A receipt for an older address must not reappear after editing it away.
    setHint((current) => current && current.email !== normalized ? null : current);
  }

  async function sendCode() {
    if (requestPending.current || cooldownRef.current > 0) return;
    const targetMode = mode;
    const targetEmail = email.trim();
    const normalized = targetEmail.toLowerCase();
    const purpose: SendPurpose = targetMode === "reset" ? "reset" : "login";
    if (!EMAIL.test(targetEmail)) {
      setError({ mode: targetMode, text: "请输入有效的邮箱地址。" });
      return;
    }
    const epoch = formEpoch.current;
    const addressAtSend = addressEpoch.current;
    requestPending.current = true;
    setRequest("send-code");
    setError(null);
    setHint(null);
    try {
      await sendEmailCode(targetEmail, purpose);
      // The throttle is global across modes; only the receipt is contextual.
      cooldownRef.current = RESEND_SECONDS;
      setCooldown(RESEND_SECONDS);
      if (
        formEpoch.current === epoch &&
        addressEpoch.current === addressAtSend &&
        modeRef.current === targetMode &&
        emailRef.current === normalized
      ) {
        setHint({ purpose, email: normalized, text: "验证码发送请求已受理。" });
      }
    } catch (reason) {
      if (
        formEpoch.current === epoch &&
        addressEpoch.current === addressAtSend &&
        modeRef.current === targetMode &&
        emailRef.current === normalized
      ) {
        setError({ mode: targetMode, text: authFailure(reason, "验证码发送失败，请稍后重试。") });
      }
    } finally {
      requestPending.current = false;
      setRequest(null);
    }
  }

  async function submit() {
    if (requestPending.current) return;
    const targetMode = mode;
    const trimmed = (targetMode === "login" ? identifier : email).trim();
    if (targetMode === "login") {
      if (!trimmed) return setError({ mode: targetMode, text: "请输入邮箱或用户名。" });
      if (!password) return setError({ mode: targetMode, text: "请输入密码。" });
    } else if (!EMAIL.test(trimmed)) {
      return setError({ mode: targetMode, text: "请输入有效的邮箱地址。" });
    }
    if ((targetMode === "code" || targetMode === "reset") && !CODE.test(code)) {
      return setError({ mode: targetMode, text: "请输入 6 位验证码。" });
    }
    if (targetMode === "register" || targetMode === "reset") {
      if (password.length < 12) return setError({ mode: targetMode, text: "密码至少 12 位。" });
      if (confirm !== password) return setError({ mode: targetMode, text: "两次输入的密码不一致。" });
    }
    const epoch = formEpoch.current;
    requestPending.current = true;
    setRequest(targetMode);
    setError(null);
    setHint(null);
    try {
      let signedIn: boolean;
      if (targetMode === "code") {
        signedIn = await authenticateWithCode(trimmed, code);
      } else if (targetMode === "reset") {
        signedIn = await resetPasswordWithCode(trimmed, code, password);
      } else {
        signedIn = await authenticate(targetMode, trimmed, password);
      }
      if (signedIn) onSignedIn();
    } catch (reason) {
      if (formEpoch.current !== epoch || modeRef.current !== targetMode) return;
      if (targetMode === "login" || targetMode === "register") {
        if (reason instanceof ResceneApiError) {
          if (reason.code === "auth.rate_limited" || reason.status === 429) setError({ mode: targetMode, text: "操作过于频繁，请稍后再试。" });
          else if (targetMode === "register" && reason.status === 409) setError({ mode: targetMode, text: "该邮箱已注册，请直接登录。" });
          else if (targetMode === "login" && (reason.status === 401 || reason.status === 403)) setError({ mode: targetMode, text: "邮箱、用户名或密码不正确。" });
          else setError({ mode: targetMode, text: reason.detail || `${TITLES[targetMode]}失败，请稍后重试。` });
        } else {
          setError({ mode: targetMode, text: `${TITLES[targetMode]}失败，请检查网络连接和设备安全存储后重试。` });
        }
      } else {
        setError({
          mode: targetMode,
          text: authFailure(reason, targetMode === "reset" ? "重置失败，请稍后重试。" : "登录失败，请稍后重试。"),
        });
      }
    } finally {
      requestPending.current = false;
      setRequest(null);
    }
  }

  const busyLabel = mode === "register" ? "正在创建…" : mode === "reset" ? "正在重置…" : "正在登录…";
  const submitLabel = mode === "register" ? "创建账号" : mode === "reset" ? "重置并登录" : "登录";
  const pending = request !== null;
  const canSubmit = !pending &&
    (mode === "login"
      ? Boolean(identifier.trim()) && Boolean(password)
      : mode === "code"
        ? Boolean(email.trim()) && code.length === 6
        : Boolean(email.trim()) && Boolean(password) && Boolean(confirm));
  const canSend = !pending && cooldown === 0 && Boolean(email.trim());
  const stackCodeRow = layout.compact || scale * fontScale >= 1.2;
  const sendPurpose: SendPurpose = mode === "reset" ? "reset" : "login";
  const normalizedEmail = email.trim().toLowerCase();
  const visibleHint = hint && hint.purpose === sendPurpose && hint.email === normalizedEmail ? hint.text : "";
  const visibleError = error?.mode === mode ? error.text : "";
  const switchDivider = { borderTopWidth: 1, borderTopColor: theme.divider, paddingTop: 4 } as const;
  const switchRow = { flexDirection: "row", flexWrap: "wrap", alignItems: "center", columnGap: 8 } as const;

  return (
    <Screen
      scroll
      title={TITLES[mode]}
    >
      <View style={{ width: "100%", maxWidth: 400, alignSelf: "center", gap: 16 }}>
        <Text style={textStyles.muted}>{DESCRIPTIONS[mode]}</Text>
        {notice ? (
          <Text accessibilityLiveRegion="polite" accessibilityRole="alert" style={textStyles.muted}>
            {notice}
          </Text>
        ) : null}
        {mode === "login" ? (
          <Field
            autoComplete="username"
            label="邮箱或用户名"
            onChangeText={setIdentifier}
            returnKeyType="next"
            textContentType="username"
            value={identifier}
          />
        ) : (
          <Field
            autoComplete="email"
            keyboardType="email-address"
            label="邮箱"
            onChangeText={changeEmail}
            returnKeyType="next"
            textContentType="emailAddress"
            value={email}
          />
        )}
        {mode === "code" || mode === "reset" ? (
          <View style={{ gap: 8 }}>
            <View style={{ flexDirection: stackCodeRow ? "column" : "row", alignItems: stackCodeRow ? "flex-start" : "flex-end", gap: 12 }}>
              <View style={stackCodeRow ? { width: "100%" } : { flex: 1 }}>
                <Field
                  autoComplete="one-time-code"
                  keyboardType="number-pad"
                  label="验证码"
                  onChangeText={(value) => setCode(value.replace(/\D/g, "").slice(0, 6))}
                  onSubmitEditing={mode === "code" ? () => void submit() : undefined}
                  returnKeyType={mode === "code" ? "go" : "next"}
                  textContentType="oneTimeCode"
                  value={code}
                />
              </View>
              <Button
                accessibilityLabel={cooldown > 0 ? `重新发送验证码，${cooldown} 秒后可重试` : "发送验证码"}
                disabled={!canSend}
                label={cooldown > 0 ? `${cooldown} 秒后可重发` : "发送验证码"}
                onPress={() => void sendCode()}
                tone="ghost"
              />
            </View>
            {visibleHint ? (
              <Text accessibilityLiveRegion="polite" style={{ color: theme.accent, fontSize: 14, lineHeight: 20 }}>
                {visibleHint}
              </Text>
            ) : null}
          </View>
        ) : null}
        {mode === "login" || mode === "register" || mode === "reset" ? (
          <Field
            key={`${mode}-password`}
            accessibilityHint={mode === "login" ? undefined : "至少 12 位"}
            autoComplete={mode === "login" ? "current-password" : "new-password"}
            hint={mode === "login" ? undefined : "至少 12 位"}
            label={mode === "reset" ? "新密码" : "密码"}
            onChangeText={setPassword}
            onSubmitEditing={mode === "login" ? () => void submit() : undefined}
            returnKeyType={mode === "login" ? "go" : "next"}
            secureTextEntry
            textContentType={mode === "login" ? "password" : "newPassword"}
            value={password}
          />
        ) : null}
        {mode === "register" || mode === "reset" ? (
          <Field
            key={`${mode}-confirm`}
            autoComplete="new-password"
            label="确认密码"
            onChangeText={setConfirm}
            onSubmitEditing={() => void submit()}
            returnKeyType="go"
            secureTextEntry
            textContentType="newPassword"
            value={confirm}
          />
        ) : null}
        {visibleError ? <ErrorText>{visibleError}</ErrorText> : null}
        <Button
          accessibilityLabel={submitLabel}
          disabled={!canSubmit}
          label={request === mode ? busyLabel : submitLabel}
          onPress={() => void submit()}
        />
        {mode === "login" ? (
          <>
            <View style={{ flexDirection: "row", flexWrap: "wrap", columnGap: 16 }}>
              <TextAction disabled={pending} label="使用邮箱验证码登录" onPress={() => changeMode("code")} />
              <TextAction disabled={pending} label="忘记密码" onPress={() => changeMode("reset")} />
            </View>
            <View style={switchDivider}>
              <View style={switchRow}>
                <Text style={textStyles.muted}>还没有账号？</Text>
                <TextAction disabled={pending} label="注册账号" onPress={() => changeMode("register")} />
              </View>
            </View>
          </>
        ) : mode === "code" ? (
          <TextAction disabled={pending} label="使用密码登录" onPress={() => changeMode("login")} />
        ) : mode === "reset" ? (
          <TextAction disabled={pending} label="返回登录" onPress={() => changeMode("login")} />
        ) : (
          <View style={switchDivider}>
            <View style={switchRow}>
              <Text style={textStyles.muted}>已有账号？</Text>
              <TextAction disabled={pending} label="返回登录" onPress={() => changeMode("login")} />
            </View>
          </View>
        )}
      </View>
    </Screen>
  );
}
