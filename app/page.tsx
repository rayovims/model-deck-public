import { Deck } from '@/components/deck';
import { AuthPanel } from '@/components/auth-panel';
import { isOwner, signedInEmail } from './owner';

export const dynamic = 'force-dynamic';

export default async function Home() {
  try {
    const email = await signedInEmail();
    return isOwner(email) ? <Deck /> : <AuthPanel ownerOnly={!!email} />;
  } catch {
    return <AuthPanel unavailable />;
  }
}
