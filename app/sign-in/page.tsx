import { AuthPanel } from '@/components/auth-panel';
import { sitesIdentity } from '@/lib/auth-runtime';

export default function SignIn() {
  return <AuthPanel chatgpt={sitesIdentity()} />;
}
