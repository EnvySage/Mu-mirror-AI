"""Tarot is an optional final-answer aside, never planning evidence."""

def render_tarot_context(context) -> str:
    if not context.HasField("divination"):
        return ""
    draw = context.divination
    if (not draw.entertainment_only or not draw.draw_id or not draw.cards
            or not context.current_date or draw.draw_date != context.current_date
            or draw.mention_mode not in ("casual", "explicit")):
        return ""
    card = draw.cards[0]
    if card.orientation not in ("", "upright", "reversed"):
        return ""
    direction = "逆位" if card.orientation == "reversed" else "正位"
    limit = ("先回应用户此刻的感受。只有这张牌贴合当前话题、能帮助接话时才顺带提及，最多一句，也可以不提。"
             if draw.mention_mode == "casual" else "用户主动提到占卜，可以简短回应实际抽到的牌和牌义。")
    return (f"当天已抽到的塔罗牌（仅供娱乐）：{card.card_name}（{direction}）；牌义：{card.interpretation}\n"
            + limit + "真实问题与感受始终优先。牌不是事实、预测或行动依据；不保证好结果，不给人贴人格标签。"
            "只提供建设性的视角，不能用‘愚者’等名称贬低用户。用户未抽牌时不可编造抽牌结果。")
