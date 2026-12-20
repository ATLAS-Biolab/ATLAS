export interface AdminUser {
  id: string;
  username: string;
  nickname: string;
  email: string | null;
  organization: string | null;
  email_verified: boolean;
  avatar_url?: string | null;
  role: string;
  is_active: boolean;
  account_state?: string;
  is_banned: boolean;
  has_password: boolean;
  created_at: string;
  updated_at: string;
}

export interface AdminUserChanges {
  role?: string;
  is_active?: boolean;
  is_banned?: boolean;
}
