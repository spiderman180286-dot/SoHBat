from aiogram.fsm.state import State, StatesGroup


class SendForm(StatesGroup):
    waiting_target = State()    # «ارسال بدون لینک»
    waiting_message = State()   # پیام ناشناس به یک مقصد مشخص


class ReplyForm(StatesGroup):
    waiting_message = State()


class EditForm(StatesGroup):
    waiting_text = State()


class SettingsForm(StatesGroup):
    waiting_anon_id = State()
    waiting_name = State()
    waiting_text = State()      # متن شروع / بیو / امضا (کلید در data)
