# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/__init__.py)
#   Purpose   : LINE/Telegram support tickets (formerly the standalone tmsupport bot): translated
#               JA<->EN tickets, automatic incident guidance from the shared knowledge base, staff
#               workflow in the bots and in the dashboard's Support desk.
#   Data flow : DF-10
#   Input     : Telegram updates (long polling), LINE webhook events, Support desk actions
#   Output    : bot messages, tmsupport_* rows
#   Used by   : main.py (runtime + LINE webhook), api/v1/tmsupport.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
