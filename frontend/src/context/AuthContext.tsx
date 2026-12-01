import { createContext, useContext, useState, useEffect, type FC, type ReactNode } from 'react'
import { User } from '../types'
import { loginApi, registerApi, getMeApi, LoginPayload, RegisterPayload } from '../api/auth'

/**
 * TOKEN STORAGE SECURITY TRADE-OFFS:
 * We store the JWT access token in browser localStorage under key 'platform_access_token'.
 *
 * Trade-offs:
 * - Strengths: Unaffected by Cross-Site Request Forgery (CSRF) because requests explicitly pass
 *   the 'Authorization: Bearer <token>' header rather than relying on ambient browser credentials.
 *   Persists session seamlessly across reloads without requiring complex session sync.
 * - Weaknesses / Caveats: localStorage is accessible to any script executing on this origin.
 *   If an Cross-Site Scripting (XSS) vulnerability exists, tokens can be read by malicious code.
 *   In high-assurance production environments with server-side BFF (Backend-for-Frontend) proxies,
 *   HttpOnly, Secure, SameSite=Strict cookies are preferred. For our standalone React SPA,
 *   localStorage provides clean, decoupled token management.
 */

const TOKEN_STORAGE_KEY = 'platform_access_token'

interface AuthContextType {
  user: User | null
  token: string | null
  loading: boolean
  isAuthenticated: boolean
  isAdmin: boolean
  login: (payload: LoginPayload) => Promise<void>
  register: (payload: RegisterPayload) => Promise<void>
  logout: () => void
}

const AuthContext = createContext<AuthContextType | undefined>(undefined)

export const AuthProvider: FC<{ children: ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null)
  const [token, setToken] = useState<string | null>(null)
  const [loading, setLoading] = useState<boolean>(true)

  useEffect(() => {
    const savedToken = localStorage.getItem(TOKEN_STORAGE_KEY)
    if (savedToken) {
      setToken(savedToken)
      getMeApi(savedToken)
        .then((fetchedUser) => {
          setUser(fetchedUser)
          setLoading(false)
        })
        .catch(() => {
          // Token expired or invalid
          localStorage.removeItem(TOKEN_STORAGE_KEY)
          setToken(null)
          setUser(null)
          setLoading(false)
        })
    } else {
      setLoading(false)
    }
  }, [])

  const login = async (payload: LoginPayload) => {
    const data = await loginApi(payload)
    localStorage.setItem(TOKEN_STORAGE_KEY, data.access_token)
    setToken(data.access_token)
    setUser(data.user)
  }

  const register = async (payload: RegisterPayload) => {
    await registerApi(payload)
    // Auto-login after registration
    await login({ username: payload.username, password: payload.password })
  }

  const logout = () => {
    localStorage.removeItem(TOKEN_STORAGE_KEY)
    setToken(null)
    setUser(null)
  }

  return (
    <AuthContext.Provider
      value={{
        user,
        token,
        loading,
        isAuthenticated: !!user,
        isAdmin: user?.role === 'admin',
        login,
        register,
        logout,
      }}
    >
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth(): AuthContextType {
  const context = useContext(AuthContext)
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider')
  }
  return context
}
