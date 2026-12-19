<template>
  <div class="login-mask">
    <div class="login-box" role="dialog" aria-modal="true" aria-label="登录">
      <h2 class="login-title">{{ initialized ? '登录' : '设置管理员密码' }}</h2>
      <p class="login-sub">
        {{ initialized ? '请输入管理员密码以访问网关' : '首次访问，请设置管理员密码（将加密保存）' }}
      </p>
      <input
        class="login-input"
        type="password"
        v-model="password"
        :aria-label="initialized ? '管理员密码' : '设置管理员密码'"
        :placeholder="initialized ? '密码' : '新密码（至少 6 位）'"
        @keyup.enter="submit"
        autofocus
      />
      <p v-if="error" class="login-error" role="alert">{{ error }}</p>
      <button class="login-btn" :disabled="loading" @click="submit">
        {{ loading ? '处理中…' : (initialized ? '登录' : '设置并进入') }}
      </button>
      <div class="card-link" role="button" tabindex="0" @click="goCardLogin" @keydown.enter.prevent="goCardLogin" @keydown.space.prevent="goCardLogin">
        <span class="card-link-icon">🔑</span>
        <span>卡密登录</span>
      </div>
      <div class="card-link admin-link" role="button" tabindex="0" @click="goCardAdmin" @keydown.enter.prevent="goCardAdmin" @keydown.space.prevent="goCardAdmin">
        <span class="card-link-icon">🛡️</span>
        <span>卡密管理员</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { login, authStatus } from '../auth.js'

const emit = defineEmits(['success'])

const password = ref('')
const error = ref('')
const loading = ref(false)
const initialized = ref(true)

onMounted(async () => {
  const st = await authStatus()
  initialized.value = st.initialized
})

async function submit() {
  const pwd = String(password.value || '')
  if (!pwd) {
    error.value = '请输入密码'
    return
  }
  if (!initialized.value && pwd.length < 6) {
    error.value = '密码至少 6 位'
    return
  }
  loading.value = true
  error.value = ''
  const r = await login(pwd)
  loading.value = false
  if (r.ok) {
    password.value = ''
    emit('success')
  } else {
    error.value = r.msg || '登录失败'
  }
}

function goCardLogin() {
  window.location.href = '/static/card-login.html'
}

function goCardAdmin() {
  window.location.href = '/static/card-admin.html'
}
</script>

<style scoped>
.login-mask {
  position: fixed;
  inset: 0;
  z-index: 9999;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #0f1115;
}
.login-box {
  width: 340px;
  padding: 32px 28px;
  border-radius: 12px;
  background: #1a1d24;
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.45);
}
.login-title {
  margin: 0 0 6px;
  font-size: 19px;
  font-weight: 600;
  color: #e8eaed;
}
.login-sub {
  margin: 0 0 18px;
  font-size: 13px;
  line-height: 1.5;
  color: #8b909a;
}
.login-input {
  width: 100%;
  box-sizing: border-box;
  padding: 10px 12px;
  font-size: 14px;
  color: #e8eaed;
  background: #12141a;
  border: 1px solid #2c303a;
  border-radius: 8px;
  outline: none;
}
.login-input:focus {
  border-color: #4a7cf7;
}
.login-error {
  margin: 10px 0 0;
  font-size: 13px;
  color: #e5636a;
}
.login-btn {
  width: 100%;
  margin-top: 18px;
  padding: 10px;
  font-size: 14px;
  font-weight: 500;
  color: #fff;
  background: #4a7cf7;
  border: none;
  border-radius: 8px;
  cursor: pointer;
}
.login-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.card-link {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  margin-top: 18px;
  padding: 10px;
  font-size: 13px;
  color: #4a7cf7;
  cursor: pointer;
  border-radius: 8px;
  border: 1px dashed #2c303a;
  transition: background 0.2s;
}
.card-link:hover {
  background: #1e2230;
}
.admin-link {
  color: #22c55e;
  border-color: #166534;
}
.admin-link:hover {
  background: #1a2e23;
}
.card-link-icon {
  font-size: 15px;
}
</style>
