import { ResceneApiError } from "@rescene/api-client";
import { useEffect, useRef, useState, type ComponentRef } from "react";
import { AccessibilityInfo, Image, Pressable, ScrollView, useWindowDimensions, View, type TextInput } from "react-native";

import { authenticate, authenticateWithCode, resetPasswordWithCode, sendEmailCode } from "../api";
import { useAppearance } from "../appearance";
import { useLayout } from "../layout";
import { Button, Card, ErrorText, Field, ScaledText as Text } from "../ui";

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
      <Text style={{ color: disabled ? theme.muted : theme.accent, fontSize: 14, lineHeight: 21, fontWeight: "600" }}>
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
  const { theme, scale, dark } = useAppearance();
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
  const announcedMode = useRef(mode);
  const emailRef = useRef(email.trim().toLowerCase());
  const passwordInput = useRef<ComponentRef<typeof TextInput>>(null);
  const confirmInput = useRef<ComponentRef<typeof TextInput>>(null);
  const codeInput = useRef<ComponentRef<typeof TextInput>>(null);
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

  // A mode switch is a navigation, not a field edit: read the new title and
  // leave focus alone so the software keyboard never opens by itself.
  useEffect(() => {
    if (announcedMode.current === mode) return;
    announcedMode.current = mode;
    AccessibilityInfo.announceForAccessibility(TITLES[mode]);
  }, [mode]);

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
  const canSubmit = !pending && (
    mode === "login"
      ? Boolean(identifier.trim()) && Boolean(password)
      : mode === "code"
        ? Boolean(email.trim()) && code.length === 6
        : mode === "register"
          ? Boolean(email.trim()) && Boolean(password) && Boolean(confirm)
          : Boolean(email.trim()) && code.length === 6 && Boolean(password) && Boolean(confirm)
  );
  const canSend = !pending && cooldown === 0 && Boolean(email.trim());
  const stackCodeRow = layout.compact || scale * fontScale >= 1.2;
  const pagePadding = layout.width >= 768 ? 40 : 24;
  const cardShadow = dark ? {} : { elevation: 2, shadowColor: "#000", shadowOffset: { width: 0, height: 4 }, shadowOpacity: 0.06, shadowRadius: 12 };
  const footerRow = { alignItems: "center", flexDirection: "row", flexWrap: "wrap", gap: 8, justifyContent: "center" } as const;
  const body = { color: theme.muted, fontSize: 14, lineHeight: 21 } as const;
  const centeredBody = { ...body, textAlign: "center" } as const;
  const sendPurpose: SendPurpose = mode === "reset" ? "reset" : "login";
  const normalizedEmail = email.trim().toLowerCase();
  const visibleHint = hint && hint.purpose === sendPurpose && hint.email === normalizedEmail ? hint.text : "";
  const visibleError = error?.mode === mode ? error.text : "";

  return (
    <ScrollView
      contentContainerStyle={{
        flexGrow: 1,
        justifyContent: "center",
        paddingHorizontal: pagePadding,
        paddingVertical: 24,
      }}
      keyboardShouldPersistTaps="handled"
      style={{ flex: 1 }}
    >
      <View style={{ alignSelf: "center", gap: 24, maxWidth: 384, width: "100%" }}>
        <View style={{ alignItems: "center", flexDirection: "row", gap: 8, justifyContent: "center" }}>
          <Image accessible={false} source={require("../../assets/icon.png")} style={{ borderRadius: 6, height: 24, width: 24 }} />
          <Text style={{ color: theme.fg, fontSize: 16, fontWeight: "600", lineHeight: 24 }}>ReScene</Text>
        </View>
        <Card style={{ borderColor: theme.border, gap: 24, padding: 24, width: "100%", ...cardShadow }}>
          <View style={{ gap: 8 }}>
            <Text accessibilityRole="header" style={{ color: theme.fg, fontSize: 20, fontWeight: "600", letterSpacing: -0.2, lineHeight: 28, textAlign: "center" }}>
              {TITLES[mode]}
            </Text>
            <Text style={centeredBody}>{DESCRIPTIONS[mode]}</Text>
          </View>
          <View style={{ gap: 24 }}>
            {mode === "login" ? (
              <>
                <Button
                  disabled={pending}
                  label="使用邮箱验证码登录"
                  onPress={() => changeMode("code")}
                  tone="ghost"
                  variant="auth"
                />
                <View style={{ alignItems: "center", flexDirection: "row", gap: 12 }}>
                  <View style={{ backgroundColor: theme.border, flex: 1, height: 1 }} />
                  <Text style={body}>或使用密码登录</Text>
                  <View style={{ backgroundColor: theme.border, flex: 1, height: 1 }} />
                </View>
              </>
            ) : null}
            {mode === "login" ? (
              <Field
                autoComplete="username"
                label="邮箱或用户名"
                onChangeText={setIdentifier}
                onSubmitEditing={() => passwordInput.current?.focus()}
                returnKeyType="next"
                submitBehavior="submit"
                textContentType="username"
                value={identifier}
                variant="auth"
              />
            ) : (
              <Field
                autoComplete="email"
                keyboardType="email-address"
                label="邮箱"
                onChangeText={changeEmail}
                onSubmitEditing={() => (mode === "code" || mode === "reset" ? codeInput.current?.focus() : passwordInput.current?.focus())}
                returnKeyType="next"
                submitBehavior="submit"
                textContentType="emailAddress"
                value={email}
                variant="auth"
              />
            )}
            {mode === "code" || mode === "reset" ? (
              <View style={{ gap: 8 }}>
                <View style={{ alignItems: stackCodeRow ? "stretch" : "flex-end", flexDirection: stackCodeRow ? "column" : "row", gap: 16 }}>
                  <View style={stackCodeRow ? { width: "100%" } : { flex: 1, minWidth: 0 }}>
                    <Field
                      autoComplete="one-time-code"
                      inputRef={codeInput}
                      keyboardType="number-pad"
                      label="验证码"
                      onChangeText={(value) => setCode(value.replace(/\D/g, "").slice(0, 6))}
                      onSubmitEditing={mode === "code" ? () => void submit() : () => passwordInput.current?.focus()}
                      returnKeyType={mode === "code" ? "go" : "next"}
                      submitBehavior="submit"
                      textContentType="oneTimeCode"
                      value={code}
                      variant="auth"
                    />
                  </View>
                  <Button
                    accessibilityLabel={cooldown > 0 ? `重新发送验证码，${cooldown} 秒后可重试` : "发送验证码"}
                    disabled={!canSend}
                    label={cooldown > 0 ? `${cooldown} 秒后可重发` : "发送验证码"}
                    onPress={() => void sendCode()}
                    tone="ghost"
                    variant="auth"
                  />
                </View>
                {visibleHint ? (
                  <Text accessibilityLiveRegion="polite" style={{ color: theme.accent, fontSize: 14, lineHeight: 21 }}>
                    {visibleHint}
                  </Text>
                ) : null}
              </View>
            ) : null}
            {mode === "register" ? (
              <View style={{ gap: 8 }}>
                <View style={{ gap: 16 }}>
                  <View>
                    <Field
                      key={`${mode}-password`}
                      accessibilityHint="至少 12 位。"
                      autoComplete="new-password"
                      inputRef={passwordInput}
                      label="密码"
                      onChangeText={setPassword}
                      onSubmitEditing={() => confirmInput.current?.focus()}
                      returnKeyType="next"
                      secureTextEntry
                      submitBehavior="submit"
                      textContentType="newPassword"
                      value={password}
                      variant="auth"
                    />
                  </View>
                  <View>
                    <Field
                      key={`${mode}-confirm`}
                      accessibilityHint="至少 12 位。"
                      autoComplete="new-password"
                      inputRef={confirmInput}
                      label="确认密码"
                      onChangeText={setConfirm}
                      onSubmitEditing={() => void submit()}
                      returnKeyType="go"
                      secureTextEntry
                      submitBehavior="submit"
                      textContentType="newPassword"
                      value={confirm}
                      variant="auth"
                    />
                  </View>
                </View>
                <Text style={body}>至少 12 位。</Text>
              </View>
            ) : mode === "reset" ? (
              <>
                <Field
                  key={`${mode}-password`}
                  accessibilityHint="至少 12 位。"
                  autoComplete="new-password"
                  hint="至少 12 位。"
                  inputRef={passwordInput}
                  label="新密码"
                  onChangeText={setPassword}
                  onSubmitEditing={() => confirmInput.current?.focus()}
                  returnKeyType="next"
                  secureTextEntry
                  submitBehavior="submit"
                  textContentType="newPassword"
                  value={password}
                  variant="auth"
                />
                <Field
                  key={`${mode}-confirm`}
                  accessibilityHint="至少 12 位。"
                  autoComplete="new-password"
                  inputRef={confirmInput}
                  label="确认密码"
                  onChangeText={setConfirm}
                  onSubmitEditing={() => void submit()}
                  returnKeyType="go"
                  secureTextEntry
                  submitBehavior="submit"
                  textContentType="newPassword"
                  value={confirm}
                  variant="auth"
                />
              </>
            ) : mode === "login" ? (
              <Field
                key={`${mode}-password`}
                autoComplete="current-password"
                inputRef={passwordInput}
                label="密码"
                labelAction={(
                  <TextAction
                    disabled={pending}
                    label="忘记密码"
                    onPress={() => changeMode("reset")}
                  />
                )}
                onChangeText={setPassword}
                onSubmitEditing={() => void submit()}
                returnKeyType="go"
                secureTextEntry
                submitBehavior="submit"
                textContentType="password"
                value={password}
                variant="auth"
              />
            ) : null}
          </View>
          {notice || visibleError ? (
            <View style={{ gap: 8 }}>
              {notice ? (
                <Text accessibilityLiveRegion="polite" accessibilityRole="alert" style={body}>
                  {notice}
                </Text>
              ) : null}
              {visibleError ? <ErrorText>{visibleError}</ErrorText> : null}
            </View>
          ) : null}
          <View style={{ gap: 16 }}>
            <Button
              accessibilityLabel={submitLabel}
              disabled={!canSubmit}
              label={request === mode ? busyLabel : submitLabel}
              onPress={() => void submit()}
              variant="auth"
            />
            {mode === "login" ? (
              <View style={footerRow}>
                <Text style={body}>还没有账号？</Text>
                <TextAction disabled={pending} label="注册账号" onPress={() => changeMode("register")} />
              </View>
            ) : mode === "register" ? (
              <View style={footerRow}>
                <Text style={body}>已有账号？</Text>
                <TextAction disabled={pending} label="返回登录" onPress={() => changeMode("login")} />
              </View>
            ) : (
              <View style={footerRow}>
                <TextAction
                  disabled={pending}
                  label={mode === "code" ? "使用密码登录" : "返回登录"}
                  onPress={() => changeMode("login")}
                />
              </View>
            )}
          </View>
        </Card>
      </View>
    </ScrollView>
  );
}
