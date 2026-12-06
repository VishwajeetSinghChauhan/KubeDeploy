import { useState, useEffect, type FC } from 'react'
import { useAuth } from '../context/AuthContext'
import { listUsersApi } from '../api/auth'
import { ClusterHealth, User } from '../types'

interface SettingsViewProps {
  clusterHealth?: ClusterHealth | null
  clusterName?: string
  environment?: string
  storagePath?: string | null
  databaseEngine?: string
}

export const SettingsView: FC<SettingsViewProps> = ({
  clusterHealth = null,
  clusterName = 'devops-platform',
  environment,
  storagePath,
  databaseEngine,
}) => {
  const { user, token, isAdmin, isAuthenticated } = useAuth()
  const [usersList, setUsersList] = useState<User[]>([])
  const [loadingUsers, setLoadingUsers] = useState(false)
  const [usersError, setUsersError] = useState<string | null>(null)

  useEffect(() => {
    if (isAdmin && token) {
      setLoadingUsers(true)
      listUsersApi(token)
        .then((data) => {
          setUsersList(data)
          setLoadingUsers(false)
        })
        .catch((err) => {
          setUsersError(err.message)
          setLoadingUsers(false)
        })
    }
  }, [isAdmin, token])

  return (
    <div>
      <div style={{ marginBottom: '1.75rem' }}>
        <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
          Platform Configuration &amp; Access Control
        </h1>
        <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
          Host execution parameters, cluster targeting, and Role-Based Access Control (RBAC).
        </p>
      </div>

      {/* Account Profile Card */}
      <div className="card">
        <h2 className="card-title" style={{ marginBottom: '0.75rem' }}>User Authentication Profile</h2>
        {isAuthenticated && user ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '1rem' }}>
            <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Username</div>
              <div style={{ fontSize: '0.95rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.2rem' }}>{user.username}</div>
            </div>
            <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Email Address</div>
              <div style={{ fontSize: '0.95rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.2rem' }}>{user.email}</div>
            </div>
            <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Assigned RBAC Role</div>
              <div style={{ marginTop: '0.2rem' }}>
                <span className={user.role === 'admin' ? 'badge badge-healthy' : 'badge badge-info'}>
                  {user.role.toUpperCase()}
                </span>
              </div>
            </div>
            <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Account Created</div>
              <div style={{ fontSize: '0.8rem', color: '#9ca3af', marginTop: '0.2rem' }}>
                {new Date(user.created_at).toLocaleDateString()}
              </div>
            </div>
          </div>
        ) : (
          <div style={{ padding: '0.75rem', color: '#9ca3af', fontSize: '0.875rem' }}>
            Not currently signed in. Use the <strong>Sign In / Register</strong> button in the top navigation to authenticate.
          </div>
        )}
      </div>

      {/* Admin User Directory Table */}
      {isAdmin && (
        <div className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Registered Platform Users (Admin View)</h2>
              <p className="card-subtitle">All active platform accounts managed by Role-Based Access Control</p>
            </div>
          </div>

          {loadingUsers && <div style={{ color: '#9ca3af', fontSize: '0.85rem' }}>Loading user directory...</div>}
          {usersError && (
            <div style={{ color: '#f87171', fontSize: '0.85rem' }}>Failed to load users: {usersError}</div>
          )}

          {!loadingUsers && !usersError && (
            <div className="table-container">
              <table>
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Username</th>
                    <th>Email</th>
                    <th>Role</th>
                    <th>Created At</th>
                  </tr>
                </thead>
                <tbody>
                  {usersList.map((u) => (
                    <tr key={u.id}>
                      <td style={{ color: '#9ca3af' }}>#{u.id}</td>
                      <td style={{ fontWeight: 600 }}>{u.username}</td>
                      <td style={{ color: '#9ca3af' }}>{u.email}</td>
                      <td>
                        <span className={u.role === 'admin' ? 'badge badge-healthy' : 'badge badge-info'}>
                          {u.role}
                        </span>
                      </td>
                      <td style={{ color: '#6b7280' }}>{new Date(u.created_at).toLocaleString()}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Host Environment & Storage Info */}
      <div className="card">
        <h2 className="card-title" style={{ marginBottom: '1rem' }}>Host Environment &amp; Storage</h2>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '1rem' }}>
          <div style={{ padding: '0.875rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Target Kubernetes Cluster</div>
            <div style={{ fontSize: '0.9rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.25rem' }}>
              {clusterHealth?.cluster_name || clusterName}
            </div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.25rem' }}>
              {clusterHealth?.kubernetes_version
                ? `${clusterHealth.node_name || 'Node'} (${clusterHealth.kubernetes_version})`
                : environment
                  ? `Environment: ${environment}`
                  : 'Configured Kubernetes control plane target'}
            </div>
          </div>

          <div style={{ padding: '0.875rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Build Workspace &amp; Artifacts Path</div>
            <div style={{ fontSize: '0.9rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.25rem', wordBreak: 'break-all' }}>
              {storagePath || (isAuthenticated ? (isAdmin ? 'Configured BUILDS_DIR' : 'Admin-restricted') : 'Sign in to inspect')}
            </div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.25rem' }}>
              {environment ? `Runtime mode: ${environment}` : 'Backend control-plane build workspace'}
            </div>
          </div>

          <div style={{ padding: '0.875rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Database Engine</div>
            <div style={{ fontSize: '0.9rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.25rem' }}>
              {databaseEngine || (isAuthenticated ? 'PostgreSQL 16' : 'Sign in to inspect')}
            </div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.25rem' }}>Control-plane relational store</div>
          </div>

          <div style={{ padding: '0.875rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Password Hashing Algorithm</div>
            <div style={{ fontSize: '0.9rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.25rem' }}>Argon2id (pwdlib)</div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.25rem' }}>Memory-hard modern cryptosuite</div>
          </div>
        </div>
      </div>
    </div>
  )
}
