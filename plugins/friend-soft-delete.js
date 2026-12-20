const crypto = require('node:crypto');

async function sessionUser(api, req, body) {
  const token = String(req.headers['x-session-token'] || body.session || '');
  if (!token) throw new Error('缺少会话');
  let session = await api.db.sessionRepository.getSessionByToken(token);
  if (!session) {
    const hashed = crypto.createHash('sha256').update(token).digest('hex');
    session = await api.db.sessionRepository.getSessionByToken(hashed);
  }
  if (!session) throw new Error('会话无效');
  if (session.expires_at && Number(session.expires_at) * 1000 < Date.now()) throw new Error('会话已过期');
  const userId = String(session.user_id || '');
  if (!userId) throw new Error('会话缺少用户');
  if (body.user_id && String(body.user_id) !== userId) throw new Error('会话与用户不匹配');
  return userId;
}

module.exports = {
  name: 'friend-soft-delete', version: '1.3.0',
  init(api) {
    // XYSky rc13 does not register this client endpoint; keep the compatibility
    // handler and delegate relationship mutations to the official repository.
    api.route('POST /service/relationship/api/v1/set_friend_soft_delete', async (req, res) => {
      try {
        const body = req.body || {};
        const userId = await sessionUser(api, req, body);
        const friendId = String(body.friend || body.friend_id || '').trim();
        if (!friendId || friendId === userId) throw new Error('好友 ID 无效');
        const soft = body.soft_deleted === true || body.soft_deleted === 1 || body.soft_deleted === 'true';
        const repo = api.db.friendshipRepository;

        if (soft) {
          await repo.softDeleteFriendBidirectional(userId, friendId);
        } else {
          await repo.restoreFriendBidirectional(userId, friendId);
        }

        api.logger.info(`friend-soft-delete user=${userId} friend=${friendId} soft=${soft}`);
        return res.json({ result: true, soft_deleted: soft });
      } catch (error) {
        api.logger.warn(`friend-soft-delete failed: ${error.message}`);
        return res.json({ result: false, error: error.message });
      }
    });

    api.logger.info('friend-soft-delete v1.3.0: client soft delete via official friendshipRepository');
  },
};
