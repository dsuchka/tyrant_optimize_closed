#!/usr/bin/python3

import os
import sys
import re
import time
import pickle
import urllib
import urllib3
import json
import atexit
import certifi
import configparser
import optparse

from random import randint
from typing import *

from xml.dom import minidom
from xml.etree import ElementTree
from xml.dom.minidom import Element

from urllib3.util.timeout import Timeout
from urllib3 import PoolManager, Retry

XML_DIR = '~/3pp/tyrant_optimize/data/'
TMP_DIR = '~' if sys.platform == 'win32' else '/tmp'

DEFAULT_USER_DB_PATH = '~/.tu-deck-grabber.udb'
DEFAULT_CONFIG_PATH = '~/.tu-deck-grabber.ini'

TUC_VERSION = 'tuc v1.1'
TUF_VERSION = 'tuf v1.1'

#PROTOCOL = 'http'
#API_HOST = 'localhost:8000'
PROTOCOL = 'https'
API_HOST = 'mobile.tyrantonline.com'
API_PATH = 'api.php'


STATIC_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/72.0.3626.96 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'DNT': '1',
    'Accept-Language': 'en-US,en;q=0.5',
    'Accept-Encoding': 'gzip, compress',
    'Connection': 'keep-alive',
    'Content-Type': 'application/x-www-form-urlencoded',
}


BASIC_BODY_PARAMS = {
    'unity': 'Unity5_4_2',
    'client_version': '80',
    'device_type': 'Chrome+72.0.3626.96',
    'os_version': 'Linux+-',
    'platform': 'Web',
}

# parse options
parser = optparse.OptionParser(
    usage="%prog [options] [command]",
    description="Commands: init, status, upgrade deck [preview], fuse deck [preview], hunt, grab, arena [refresh|target_user_id], brawl [all|rank], war [slot_id], exit. "
                "Use status for cached account and event energy, init to refresh. "
                "Use claim all or claim <brawl|war|raid|conquest> for event rewards. "
                "Use arena refresh to reroll opponents for 50 gold without fighting. "
                "Use brawl rank to see points and nearby ranks, or brawl all to spend "
                "available Brawl energy. Other battle commands "
                "play one fight. Arena defaults to the first "
                "available opponent and war to slot 1."
)

parser.add_option('-u', '--user', metavar='LOGIN', action='store', help='select user')
parser.add_option('-c', '--config', metavar='FILE',
    action='store', default = DEFAULT_CONFIG_PATH,
    help='specify config file [default: %default]'
)
parser.add_option('-b', '--user-db', metavar='FILE',
    action='store', default = DEFAULT_USER_DB_PATH,
    help='specify user-db file [default: %default]'
)
(options, args) = parser.parse_args()

# parse config
config = configparser.ConfigParser(interpolation=None)
config_fname = os.path.expanduser(options.config)
if not os.path.exists(config_fname):
    print('ERROR: no such config file: {}'.format(config_fname))
    sys.exit(1)
config.read(config_fname)

# setup personal params
login = options.user or config['CORE']['default_login']
if login not in config:
    print('ERROR: no section named \'{}\' in config file: {}'.format(login, config_fname))
    sys.exit(1)
PERSONAL_BODY_PARAMS = dict(config[login].items())
PERSONAL_URL_PARAMS = {}
PERSONAL_URL_PARAMS['user_id'] = PERSONAL_BODY_PARAMS['user_id']

def getFirstChildNode(n, nodeType, nodeName=None):
    if not n:
        return None
    try:
        return next(filter(
            lambda n: n.nodeType == nodeType and (
                nodeName is None or n.nodeName == nodeName
            ), n.childNodes
        ))
    except StopIteration:
        return None

def getAllChildNodes(n, nodeType, nodeName=None):
    if not n:
        return None
    return list(filter(
        lambda n: n.nodeType == nodeType and (
            nodeName is None or n.nodeName == nodeName
        ), n.childNodes
    ))

def getFirstChildElementNode(n, nodeName):
    return getFirstChildNode(n, Element.ELEMENT_NODE, nodeName)

def getFirstChildTextNodeValue(n):
    try:
        return getFirstChildNode(n, Element.TEXT_NODE).nodeValue
    except AttributeError:
        return None

def getAllChildElementNodes(n, nodeName):
    return getAllChildNodes(n, Element.ELEMENT_NODE, nodeName)


class UserDbEntry:
    def __init__(self, kv):
        self.user_id = int(kv['user_id'])
        self.name = kv['name']
        self.guild_name = (kv['guild_name'] or '') if ('guild_name' in kv) else ''
        self.level = int(kv['level'])
        self.elo = int(kv['hunting_elo'])
        self._refreshed_at = int(time.time())
    def __cmp__(self, other):
        if self.user_id > other.user_id: return 1
        if self.user_id < other.user_id: return -1
        if self.name > other.name: return 1
        if self.name < other.name: return -1
        if self.guild_name > other.guild_name: return 1
        if self.guild_name < other.guild_name: return -1
        if self.level > other.level: return 1
        if self.level < other.level: return -1
        return 0
    def __eq__(self, other):
        return self.__cmp__(other) == 0
    def __str__(self):
        return '[{}] {} ({} lvl / elo: {})'.format(self.guild_name, self.name, self.level, self.elo)

class UserDb:
    def __init__(self, entries = None):
        self.id2entry = dict((x.user_id, x) for x in (entries or []))
        self._dirty = False
    def append(self, entry):
        self.id2entry[entry.user_id] = entry
        self._refreshed_at = int(time.time())
        self._dirty = True
    def getByUserId(self, uid):
        if uid in self.id2entry:
            return self.id2entry[uid]
        return None
    def size(self):
        return len(self.id2entry)

user_db = UserDb()

udb_fname = os.path.expanduser(options.user_db)
if os.path.exists(udb_fname):
    with open(udb_fname, 'rb') as f:
        user_db = pickle.load(f)
        print('INFO: user-db(total {} entries) loaded from dump: {}'.format(user_db.size(), udb_fname))

id_to_cards = {}
fusion_from_cards = {}
fusion_into_cards = {}

faction_id_to_name_scname_tuple = {
    1: ('Imperial', 'im'),
    2: ('Raider', 'rd'),
    3: ('Bloodthirsty', 'bt'),
    4: ('Xeno', 'xn'),
    5: ('Righteous', 'rt'),
    6: ('Progenitor', 'pg'),
}

rarity_id_to_name_scname_tuple = {
    1: ('Common', 'cm'),
    2: ('Rare', 'rr'),
    3: ('Epic', 'ep'),
    4: ('Legendary', 'lg'),
    5: ('Vindicator', 'vd'),
    6: ('Mythic', 'mt'),
}

fusion_id_to_name = {
    0: 'Single',
    1: 'Dual',
    2: 'Quad',
}

def getFactionName(factionId):
    if factionId in faction_id_to_name_scname_tuple:
        return faction_id_to_name_scname_tuple[factionId][0]
    return '(Unknown faction: {})'.format(factionId)

def getFactionShortcutName(factionId):
    if factionId in faction_id_to_name_scname_tuple:
        return faction_id_to_name_scname_tuple[factionId][1]
    return '(Unknown faction: {})'.format(factionId)

def getRarityName(rarityId):
    if rarityId in rarity_id_to_name_scname_tuple:
        return rarity_id_to_name_scname_tuple[rarityId][0]
    return '(Unknown rarity: {})'.format(rarityId)

def getRarityShortcutName(rarityId):
    if rarityId in rarity_id_to_name_scname_tuple:
        return rarity_id_to_name_scname_tuple[rarityId][1]
    return '(Unknown rarity: {})'.format(rarityId)

def getFusionName(fusionId):
    if fusionId in fusion_id_to_name:
        return fusion_id_to_name[fusionId]
    return '(Unknown fusion: {})'.format(fusionId)

def parseUnitSkills(root):
    skills = []
    for skill_node in getAllChildElementNodes(root, 'skill'):
        skill = {}
        for x in ('id', 'x', 'y', 'all', 'trigger', 'n', 'c', 's', 'card_id'):
            v = skill_node.getAttributeNode(x)
            if v and (v.value != '0'):
                skill[x] = v.value
        if 'id' not in skill:
            raise Exception('skill without id: {}'.format(skill))
        skills.append(skill)
    return skills

def formatUnitSkill(skill):
    fmt = skill['id']
    if 'trigger' in skill and skill['trigger']:
        fmt = '[On {}] {}'.format(skill['trigger'], fmt)
    if 'n' in skill and skill['n']:
        fmt += ' ' + str(skill['n'])
    elif 'all' in skill and skill['all']:
        fmt += ' all'
    if 'y' in skill and skill['y']:
        fmt += ' ' + getFactionName(int(skill['y']))
    if 's' in skill and skill['s']:
        fmt += ' ' + str(skill['s'])
    if 'x' in skill and skill['x']:
        fmt += ' ' + str(skill['x'])
    if 'c' in skill and skill['c']:
        fmt += ' every ' + str(skill['c'])
    if 'card_id' in skill and skill['card_id']:
        fmt += ' [card "{}"]'.format(getCardNameById(int(skill['card_id'])))
    return fmt

# fusions
xml_fname = os.path.join(os.path.expanduser(XML_DIR), 'fusion_recipes_cj2.xml')
while os.path.exists(xml_fname):
    st = os.stat(xml_fname)
    xml_file_hash = int(st.st_mtime * 0x1b1 + st.st_size) & 0xFFFFFFFF
    print('INFO: fusion recipes xml file: {} (hash: 0x{:08x})'.format(xml_fname, xml_file_hash))

    dump_fname = re.sub(r'\.xml$', '.pck', xml_fname)
    if os.path.exists(dump_fname):
        with open(dump_fname, 'rb') as f:
            xmagic = pickle.load(f)
            if xmagic != TUF_VERSION:
                print('INFO: reloading {}: old format'.format(xml_fname))
            else:
                xhash = pickle.load(f)
                if xhash == xml_file_hash:
                    fusion_from_cards.update(pickle.load(f))
                    fusion_into_cards.update(pickle.load(f))
                    print('INFO: image of {} loaded from dump: {}'.format(xml_fname, dump_fname))
                    break
                print('INFO: reloading {}: dumped hash(0x{:08x}) <> actual hash(0x{:08x})'.format(xml_fname, xhash, xml_file_hash))

    xml = minidom.parse(xml_fname)
    root = getFirstChildElementNode(xml, 'root')
    for recp in getAllChildElementNodes(root, 'fusion_recipe'):
        def recp_get(name, castType=None, defValue=None):
            v = getFirstChildTextNodeValue(getFirstChildElementNode(recp, name))
            return defValue if not v else castType(v) if castType else v
        card_id = recp_get('card_id', int)
        for res in getAllChildElementNodes(recp, 'resource'):
            def recp_get_attr(attr, castType=None, defValue=None):
                v = res.getAttributeNode(attr).value
                return defValue if not v else castType(v) if castType else v
            res_card_id = recp_get_attr('card_id', int)
            count = recp_get_attr('number', int)

            # id -> {resources=count}
            if (card_id not in fusion_from_cards):
                fusion_from_cards[card_id] = {}
            fusion_from_cards[card_id][res_card_id] = count

            # id -> [available fusions]
            if (res_card_id not in fusion_into_cards):
                fusion_into_cards[res_card_id] = []
            if (card_id not in fusion_into_cards[res_card_id]):
                fusion_into_cards[res_card_id].append(card_id)

    # dump file image
    with open(dump_fname, 'wb') as f:
        pickle.dump(TUF_VERSION, f)
        pickle.dump(xml_file_hash, f)
        pickle.dump(fusion_from_cards, f)
        pickle.dump(fusion_into_cards, f)
        print('INFO: {} parsed & image saved to dump: {}'.format(xml_fname, dump_fname))
    break # exit loop

# cards
for i in range(1, 100):
    xml_fname = os.path.join(os.path.expanduser(XML_DIR), 'cards_section_{}.xml'.format(i))
    if not os.path.exists(xml_fname):
        break
    st = os.stat(xml_fname)
    xml_file_hash = int(((st.st_mtime * 31) + i) * 31 + st.st_size) & 0xFFFFFFFF
    print('INFO: next cards xml file: {} (hash: 0x{:08x})'.format(xml_fname, xml_file_hash))

    dump_fname = re.sub(r'\.xml$', '.pck', xml_fname)
    if os.path.exists(dump_fname):
        with open(dump_fname, 'rb') as f:
            xmagic = pickle.load(f)
            if xmagic != TUC_VERSION:
                print('INFO: reloading {}: old format'.format(xml_fname))
            else:
                xhash = pickle.load(f)
                if xhash == xml_file_hash:
                    id_to_cards.update(pickle.load(f))
                    print('INFO: image of {} loaded from dump: {}'.format(xml_fname, dump_fname))
                    continue
                print('INFO: reloading {}: dumped hash(0x{:08x}) <> actual hash(0x{:08x})'.format(xml_fname, xhash, xml_file_hash))

    file_cards_by_id = {}
    xml = minidom.parse(xml_fname)
    root = getFirstChildElementNode(xml, 'root')
    for unit in getAllChildElementNodes(root, 'unit'):
        def unit_get(name, castType=None, defValue=None, unit=unit):
            v = getFirstChildTextNodeValue(getFirstChildElementNode(unit, name))
            return defValue if not v else castType(v) if castType else v
        cards = []
        card = {}
        card['id'] = unit_get('id', int)
        card['name'] = unit_get('name')
        card['set'] = unit_get('set', int) or 0
        card['fusion'] = unit_get('fusion_level', int) or 0
        card['attack'] = unit_get('attack', int) or 0
        card['hp'] = unit_get('health', int) or 0
        card['delay'] = unit_get('cost', int) or 0
        card['rarity'] = unit_get('rarity', int) or 1
        card['faction'] = unit_get('type', int) or 1
        card['level'] = unit_get('level', int) or 1

        if card['id'] is None:
            print('Warning: file {}: found an unit(name={}) without id'.format(xml_fname, card['name']))
            continue

        if card['name'] is None:
            print('Warning: file {}: found an unit(id={}) without name'.format(xml_fname, card['id']))
            continue

        level_raw = unit_get('level')
        card['full_name'] = '{}-{}'.format(card['name'], card['level'])
        card['maxed'] = False
        low_level_id = card['id']
        top_level_id = card['id']
        file_cards_by_id[top_level_id] = card

        card['skills'] = parseUnitSkills(unit)

        cards.append(card)

        card_prev = card
        for upgrade in getAllChildElementNodes(unit, 'upgrade'):
            def upgrade_get(name, castType=None, defValue=None):
                return unit_get(name, castType=castType, unit=upgrade, defValue=defValue)
            card_next = {}
            card_next.update(card_prev)
            card_next['id'] = upgrade_get('card_id', int)
            card_prev['next_id'] = card_next['id']
            card_next['prev_id'] = card_prev['id']
            card_next['level'] = upgrade_get('level', int)
            card_next['hp'] = upgrade_get('health', int) or card_prev['hp']
            card_next['attack'] = upgrade_get('attack', int) or card_prev['attack']
            card_next['delay'] = upgrade_get('cost', int) or card_prev['delay']
            card_next['full_name'] = '{}-{}'.format(card_next['name'], card_next['level'])
            card_next['skills'] = parseUnitSkills(upgrade) or card_prev['skills']
            top_level_id = card_next['id']
            file_cards_by_id[top_level_id] = card_next
            cards.append(card_next)
            card_prev = card_next

        file_cards_by_id[top_level_id]['full_name'] = card['name']
        file_cards_by_id[top_level_id]['maxed'] = True

        for card in cards:
            card['low_id'] = low_level_id
            card['top_id'] = top_level_id

    # dump file image
    with open(dump_fname, 'wb') as f:
        pickle.dump(TUC_VERSION, f)
        pickle.dump(xml_file_hash, f)
        pickle.dump(file_cards_by_id, f)
        print('INFO: {} parsed & image saved to dump: {}'.format(xml_fname, dump_fname))
    id_to_cards.update(file_cards_by_id)

# apply orig_set (only for fusions with single source)
for card in id_to_cards.values():
    def get_orig_set(card):
        if (not card): return None
        if (not card['fusion']): return card['set']
        res = fusion_from_cards.get(card['low_id'])
        if (not res) or (len(res) != 1): return None
        return get_orig_set(id_to_cards.get(next(iter(res.keys()))))
    orig_set = get_orig_set(card)
    if (orig_set):
        card['orig_set'] = orig_set

def getCardNameById(card_id):
    if (card_id in id_to_cards):
        return id_to_cards[card_id]['full_name']
    return '[{}]'.format(card_id)

def getCardNameByIdWithIdPrefix(card_id):
    if (card_id in id_to_cards):
        nm = id_to_cards[card_id]['full_name']
        return f'[{card_id}] {nm}'
    return '[{}] (--no name--)'.format(card_id)

def getFirstCardByName(card_name, defValue = None):
    for c in id_to_cards.values():
        if (c['full_name'] == card_name):
            return c
    return defValue

def encodeUrlParams(kvmap):
    return '&'.join('{}={}'.format(k, v) for (k, v) in kvmap.items())

class TUApiRequestData:
    HTTP_VERB_POST = 'POST'
    HTTP_VERB_GET = 'GET'

    def __init__(self):
        self.verb = TUApiRequestData.HTTP_VERB_POST
        self.url_params = {}
        self.body_params = {}

    def updateUrlParams(self, params):
        self.url_params.update(params)

    def setUrlParamMessage(self, message):
        self.url_params['message'] = message

    def getUrlParamMessage(self):
        return self.url_params['message']

    def updateBodyParams(self, params):
        self.body_params.update(params)

    def setDefaultParams(self, api_stat_name):
        self.url_params.update(PERSONAL_URL_PARAMS)
        if api_stat_name:
            self.body_params.update({
                'api_stat_name': api_stat_name,
                'api_stat_time': str(randint(222,7777)),
            })
        self.body_params.update({
            'data_usage': str(randint(11111, 888888)),
            'timestamp': str(int(time.time())),
        })
        self.body_params.update(BASIC_BODY_PARAMS)
        self.body_params.update(PERSONAL_BODY_PARAMS)

    def getUrlParamsEncoded(self):
        return encodeUrlParams(self.url_params)

    def getBodyParamsEncoded(self):
        return encodeUrlParams(self.body_params)

class ApiError(Exception):
    pass


class TUApiClient:
    EVENT_KEYS = ('active_brawl_data', 'player_brawl_data', 'active_war_event',
                  'faction_war', 'current_raids', 'raid_info', 'conquest_data')

    def __init__(self, http, login, defaultTries = 3):
        self.http = http
        self.defaultTries = defaultTries
        self.lastBuybackData = {}
        self.lastUserCards = {}
        self.lastUserDecks = {}
        self.lastUserData = {}
        self.lastEventData = None
        self.login = login

    def __enrich_last_data(self, resp, method_name):
        # A full init drops expired events. Other replies only update returned fields.
        if method_name == 'init':
            if not resp.get('user_data'):
                return
            self.lastEventData = {}
        if self.lastEventData is not None:
            for key in self.EVENT_KEYS:
                if key in resp:
                    self.lastEventData[key] = resp[key]
        if ('buyback_data' in resp):
            self.lastBuybackData = resp['buyback_data']
        if ('user_cards' in resp):
            self.lastUserCards = resp['user_cards']
        if ('user_data' in resp):
            self.lastUserData = resp['user_data']
        if ('user_decks' in resp):
            self.lastUserDecks = resp['user_decks']

    def getUserName(self):
        if self.lastUserData and 'name' in self.lastUserData:
            return self.lastUserData['name']
        return 'login:' + self.login

    def __run_api_req_with_retries(self,
            method_name,
            request_data,
            tries = None,
            check_result: bool = True,
            battle: bool = False
        ):
        no_retry = battle or method_name in ('fuseCard', 'upgradeCard')
        try_no = 0
        tries = (self.defaultTries) if (tries is None) else (tries)
        while (try_no < tries):
            try_no += 1
            r = self.http.request(
                request_data.verb,
                '{}://{}/{}?{}'.format(PROTOCOL, API_HOST, API_PATH, request_data.getUrlParamsEncoded()),
                headers = STATIC_HEADERS,
                decode_content = True,
                retries = False if no_retry else None,
                redirect = not no_retry,
                body = request_data.getBodyParamsEncoded()
            )
            if r.status != 200:
                raise ApiError(f'{method_name}: HTTP {r.status}')
            data = r.data.decode('UTF-8')
            if no_retry:
                if not data:
                    raise ApiError(f'{method_name}: empty response')
                resp = json.loads(data)
                if not isinstance(resp, dict):
                    raise ApiError(f'{method_name}: expected a JSON object')
                if str(resp.get('result')).lower() in ('0', 'false') or resp.get('error'):
                    reason = resp.get('result_message') or resp.get('error') or 'request rejected'
                    raise ApiError(f'{method_name}: {reason}')
                self.__enrich_last_data(resp, method_name)
                return resp
            if not data:
                print('WARN: {}: no data (try #{})'.format(method_name, try_no))
                continue
            tmp_dir = os.path.expanduser(TMP_DIR)
            prev_name, last_name = [
                '{}/.tu-deck-grabber.{}.{}'.format(tmp_dir, method_name, x)
                    for x in ('prev', 'last')]
            if os.path.exists(last_name):
                if os.path.exists(prev_name):
                    os.unlink(prev_name)
                os.rename(last_name, prev_name)
            with open(last_name, 'wb') as f:
                f.write(bytes(data, 'UTF-8'))
                f.flush()
            resp = json.loads(data)
            self.__enrich_last_data(resp, method_name)
            if (check_result):
                rslt = resp.get('result', None)
                rmsg = resp.get('result_message') or []
                if (not rslt):
                    print(f'ERROR: {method_name}: {rslt is None and "no" or "negative"} result')
                    for i in range(len(rmsg)):
                        print(f' /!\\ *** \x1b[41;37;1m{rmsg[i]}\x1b[0m *** /!\\')
                    return None
            return resp
        print(f'ERROR: {method_name}: no data (all tries are spent)')
        return None

    def __mkRequestData(self, method_name, body_params, api_stat_name = None):
        request_data = TUApiRequestData()
        request_data.setUrlParamMessage(method_name)
        request_data.setDefaultParams(api_stat_name or method_name)
        request_data.updateBodyParams(body_params)
        return request_data

    def battle_request(self, message, **params):
        rd = self.__mkRequestData(message, params or {'dummy': 'data'})
        rd.updateBodyParams({'message': message})
        # A retry after a timeout could spend another attack or charge gold twice.
        return self.__run_api_req_with_retries(message, rd, tries=1, check_result=False,
                                               battle=True)

    def getUserAccount(self):
        rd = self.__mkRequestData('getUserAccount', { 'udid': 'n/a' }, api_stat_name = None)
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd, check_result = False)

    def runInit(self):
        rd = self.__mkRequestData('init', {}, api_stat_name = 'getUserAccount')
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd, check_result = False)

    def getHuntingTargets(self):
        rd = self.__mkRequestData('getHuntingTargets', {
            'dummy': 'data',
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd, check_result = False)

    def getBattleResults(self):
        rd = self.__mkRequestData('getBattleResults', {
            'battle_id': '0',
            'host_id': '0',
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd, check_result = False)

    def upgradeCard(self, cid, in_deck: bool = False):
        rd = self.__mkRequestData('upgradeCard', {
            'in_deck': str(int(in_deck)),
            'card_id': str(cid),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def fuseCard(self, cid):
        rd = self.__mkRequestData('fuseCard', {
            'card_id': str(cid),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def salvageCard(self, cid):
        rd = self.__mkRequestData('salvageCard', {
            'card_id': str(cid),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def buybackCard(self, cid, count: int = 1):
        rd = self.__mkRequestData('buybackCard', {
            'card_id': str(cid),
            'number': str(count),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def salvageL1CommonCards(self):
        rd = self.__mkRequestData('salvageL1CommonCards', {})
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def salvageL1RareCards(self):
        rd = self.__mkRequestData('salvageL1RareCards', {})
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def buyGold20x(self):
        rd = self.__mkRequestData('buyStorePromoGold', {
            'expected_cost': '2000',
            'item_id': '48',
            'item_type': '3',
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def setActiveDeck(self, deck_id: int):
        rd = self.__mkRequestData('setActiveDeck', {
            'deck_id': str(deck_id),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def setDefenseDeck(self, deck_id: int):
        rd = self.__mkRequestData('setDefenseDeck', {
            'deck_id': str(deck_id),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def setDeckCards(self,
            deck_id: int,
            dominion_id: int,
            commander_id: int,
            card_ids: List[int],
            active: bool = False
        ):
        card_map = {}
        for cid in card_ids:
            card_map[cid] = card_map.get(cid, 0) + 1
        if card_map:
            card_map_texted = '{'
            for k, v in card_map.items():
                card_map_texted += f'"{k}":"{v}",'
            card_map_texted = card_map_texted[:-1] + '}'
        else:
            card_map_texted = '{}'
        rd = self.__mkRequestData('setDeckCards', {
            'deck_id': str(deck_id),
            'dominion_id': str(dominion_id),
            'commander_id': str(commander_id),
            'cards': card_map_texted,
            'activeYN': str(int(active)),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def setDeckDominion(self, deck_id: int, dominion_id: int):
        rd = self.__mkRequestData('setDeckDominion', {
            'deck_id': str(deck_id),
            'dominion_id': str(dominion_id),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def respecDominionCard(self, card_id: int):
        rd = self.__mkRequestData('respecDominionCard', {
            'card_id': str(card_id),
        })
        return self.__run_api_req_with_retries(rd.getUrlParamMessage(), rd)

    def getDecksText(self, card_id2name_resolver = getCardNameById):
        if (not self.lastUserDecks):
            return None
        txt = '// Begin decks dump for user: {}\n'.format(self.getUserName())
        def _get_attr(d, name, typ=str):
            if (name not in d) or (d[name] is None):
                return None
            return typ(d[name])
        decks = list(self.lastUserDecks.values())
        decks.sort(key = lambda x: _get_attr(x, 'card_id', typ=int) or 0)
        for deck in decks:
            deck_id = _get_attr(deck, 'deck_id', typ=int)
            txt += '\n// Deck #' + str(deck_id)
            name = _get_attr(deck, 'name')
            if name:
                txt += ' "{}"'.format(name)
            if _get_attr(self.lastUserData, 'active_deck', typ=int) == deck_id:
                txt += ' (active)'
            if _get_attr(self.lastUserData, 'defense_deck', typ=int) == deck_id:
                txt += ' (defense)'
            txt += '\n'
            deck_txt = card_id2name_resolver(_get_attr(deck, 'commander_id', typ=int))
            dom_id = _get_attr(deck, 'dominion_id', typ=int)
            if dom_id:
                deck_txt += ', ' + card_id2name_resolver(dom_id)
            deck_cards = deck.get('cards', {})
            if deck_cards:
                for card_id, card_count in deck_cards.items():
                    deck_txt += ', ' + card_id2name_resolver(int(card_id))
                    if int(card_count) > 1:
                        deck_txt += ' #' + str(card_count)
            txt += '{}.deck_{}: {}\n'.format(self.getUserName(), deck_id, deck_txt)
        txt += '\n// End of decks dump\n'
        return txt

    def getCardsText0(self, data, number_field, card_id2name_resolver = getCardNameById):
        txt = ''
        factions = [1, 2, 3, 4, 5, 6]
        rarities = [6, 5, 4, 3]
        f_r_cards = {}
        def _set_f_r_cards(c_id, count):
            if (c_id not in id_to_cards):
                raise Exception('No such card: id=' + str(c_id))
            c = id_to_cards[c_id]
            f = c['faction']
            r = c['rarity']
            if f not in f_r_cards:
                f_r_cards[f] = {}
            if r not in f_r_cards[f]:
                f_r_cards[f][r] = {}
            f_r_cards[f][r][c_id] = count
        for c_id, c_obj in data.items():
            c_id = int(c_id)
            count = int(number_field in c_obj and c_obj[number_field] or 0)
            if count:
                _set_f_r_cards(c_id, count)
        for f in factions:
            if (f not in f_r_cards):
                continue
            txt += '\n// *** [ {} ] ***\n'.format(getFactionName(f))
            for r in rarities:
                if r not in f_r_cards[f]:
                    continue
                txt += '// ++ (( {} )) ++\n'.format(getRarityName(r))
                for c_id, count in f_r_cards[f][r].items():
                    txt += card_id2name_resolver(c_id)
                    txt += ' (+' + str(count) + ')'
                    txt += '\n'
        return txt

    def getBuybackText(self, card_id2name_resolver = getCardNameById):
        if (not self.lastBuybackData):
            return None
        txt = '// Buyback cards of user "{}"\n'.format(self.getUserName())
        txt += self.getCardsText0(self.lastBuybackData, 'number', card_id2name_resolver)
        return txt

    def getCardsText(self, card_id2name_resolver = getCardNameById):
        if (not self.lastUserCards):
            return None
        txt = '// Cards of user "{}" (without buyback)\n'.format(self.getUserName())
        txt += self.getCardsText0(self.lastUserCards, 'num_owned', card_id2name_resolver)
        return txt

def arena_target(client, requested):
    data = client.battle_request("getHuntingTargets")
    if str((data.get("user_data") or {}).get("stamina")) == "0":
        raise ApiError("No arena stamina")
    targets = data.get("hunting_targets") or {}
    entries = targets.items() if isinstance(targets, dict) else enumerate(targets)
    for key, entry in entries:
        if not isinstance(entry, dict):
            continue
        uid = entry.get("user_id", key if isinstance(targets, dict) else None)
        if str(uid).isdigit() and int(uid) > 0 and requested in (None, int(uid)):
            return int(uid)
    raise ApiError("No matching arena opponent. Run hunt to see the current list.")


def play_battle(client, mode, selection):
    if mode == "arena":
        target = arena_target(client, selection)
        reply = client.battle_request("startHuntingBattle", target_user_id=target)
    elif mode == "brawl":
        reply = client.battle_request("fightBrawlBattle")
    else:
        war = client.battle_request("updateFactionWar").get("faction_war")
        if not isinstance(war, dict) or not war:
            raise ApiError("No active guild war")
        if str(war.get("battle_energy")) == "0":
            raise ApiError("No guild war energy")
        reply = client.battle_request("startFactionWarBattle", slot_id=selection or 1)

    battle = reply.get("battle_data")
    if not isinstance(battle, dict) or not battle:
        raise ApiError("Missing battle_data. Check the last battle with grab.")
    battle_id = battle.get("battle_id")
    if battle.get("winner") is None and battle.get("end_time") in (None, "", 0, "0"):
        if not str(battle_id).isdigit() or int(battle_id) <= 0:
            raise ApiError("Missing battle ID. Check the last battle with grab.")
        reply = client.battle_request("playCard", battle_id=battle_id,
                            host_id=PERSONAL_BODY_PARAMS["user_id"], skip=1)
        result = reply.get("battle_data")
        if not isinstance(result, dict) or str(result.get("battle_id", battle_id)) != str(battle_id):
            raise ApiError("Cannot match battle result. Check with grab.")
        battle = {**battle, **result}

    winner = str(battle.get("winner")).lower()
    if winner in ("1", "true"):
        outcome = "Win"
    elif winner in ("0", "false"):
        outcome = "Lose"
    else:
        raise ApiError("Outcome unknown. Use grab to check before starting another battle.")
    print(f"{mode}: {outcome} (battle {battle_id}, opponent {battle.get('enemy_name') or '?'})")
    if battle.get("card_map") and "host_is_attacker" in battle:
        print_deck(battle, mode=mode)


def show_brawl_rank(client):
    state = client.battle_request("init")
    if not state.get("active_brawl_data"):
        print("No active Brawl.")
        return

    player = state.get("player_brawl_data") or {}
    user = state.get("user_data") or {}
    reply = client.battle_request("getBrawlLeaderboard")
    entries = reply.get("brawl_leaderboard") or []
    if isinstance(entries, dict):
        entries = entries.values()
    rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rank = str(entry.get("rank"))
        if rank.isdecimal() and int(rank) > 0:
            rows.append((int(rank), entry))
    rows.sort(key=lambda row: row[0])

    # Player rows may also carry a faction ID. Match those by user ID only.
    guild_board = any(row.get("faction_id") for _, row in rows) and not any(
        str(row.get("user_id", "")).isdigit() and int(row["user_id"]) > 0
        for _, row in rows
    )
    if guild_board:
        key = "faction_id"
        own_id = player.get(key) or user.get(key)
        label = "Your guild"
        print(f"Personal points: {player.get('points', '?')}")
    else:
        key = "user_id"
        own_id = user.get(key) or PERSONAL_BODY_PARAMS[key]
        label = "You"

    own = None
    if own_id and str(own_id) != "0":
        own = next((row for _, row in rows if str(row.get(key)) == str(own_id)), None)
    if own is None and guild_board:
        print("Your guild is missing from the returned leaderboard.")
        return
    rank = own["rank"] if own else player.get("current_rank")
    fallback_points = "?" if guild_board else player.get("points", "?")
    points = (own or {}).get("points", fallback_points)
    if not str(rank).isdecimal() or int(rank) == 0:
        print(f"{label}: rank unavailable, {points} points")
        return
    rank = int(rank)
    print(f"{label}: #{rank}, {points} points")
    nearby = [(place, row) for place, row in rows if abs(place - rank) <= 3]
    if not any(row is not own for _, row in nearby):
        print("No nearby ranks returned.")
        return
    print("    Rank     Points  Name")
    for place, row in nearby:
        marker = ">" if row is own else " "
        print(f"{marker} {place:>6} {str(row.get('points', '?')):>10}  {row.get('name') or '?'}")


def play_all_brawl(client):
    previous_energy = None
    completed = 0
    while True:
        state = client.battle_request("init")
        if not state.get("active_brawl_data"):
            print("No active Brawl.")
            break
        player = state.get("player_brawl_data")
        energy = player.get("energy") if isinstance(player, dict) else None
        remaining = energy.get("battle_energy") if isinstance(energy, dict) else energy
        if not str(remaining).isdecimal():
            raise ApiError("Cannot determine Brawl energy. Stopping.")
        remaining = int(remaining)
        if remaining == 0:
            break
        if previous_energy is not None and remaining >= previous_energy:
            raise ApiError("Brawl energy did not decrease. Check the last battle with grab.")
        print(f"Brawl energy: {remaining}")
        play_battle(client, "brawl", None)
        completed += 1
        previous_energy = remaining
    print(f"Brawl fights completed: {completed}")


def doHuntAndEnrichUserDb(client, refresh=False):
    global orig_res
    if refresh:
        res = client.battle_request("buyRivalsRefresh")
        if not res.get("hunting_targets"):
            raise ApiError("No opponents returned. Check hunt and init before spending gold again.")
        gold = (res.get("user_data") or {}).get("money")
        if gold is not None:
            print(f"Gold: {gold}")
    else:
        res = client.getHuntingTargets()
    orig_res = res
    if (not res) or ('hunting_targets' not in res):
        print('WARN: hunt failed')
        return
    res = res['hunting_targets']
    entries = res.items() if isinstance(res, dict) else enumerate(res)
    for uid, entry in entries:
        if isinstance(res, dict) and 'user_id' not in entry:
            entry = dict(entry, user_id=uid)
        new_entry = UserDbEntry(entry)
        print(f'arena {new_entry.user_id}  {new_entry}')
        old_entry = user_db.getByUserId(new_entry.user_id)
        if old_entry is None:
            user_db.append(new_entry)
            print('INFO: user-db: added entry: {}'.format(new_entry))
        else:
            if new_entry == old_entry:
                continue
            print('INFO: user-db: upgraded entry: {} -> {}'.format(old_entry, new_entry))
            user_db.append(new_entry)
    if user_db._dirty:
        user_db._dirty = False
        tmp_udb_fname = udb_fname + '~'
        old_udb_fname = udb_fname + '.old'
        with open(tmp_udb_fname, 'wb') as f:
            pickle.dump(user_db, f)
        if (os.path.exists(udb_fname)):
            os.renames(udb_fname, old_udb_fname)
        os.renames(tmp_udb_fname, udb_fname)
        print('INFO: user-db: synced to disk: {} (total {} entries)'.format(udb_fname, user_db.size()))

def doGrabLastDeck(client, *custom_suffix):
    global orig_res
    res = orig_res = client.getBattleResults()
    if (not res) or ('battle_data' not in res):
        print('WARN: grab failed')
        return
    print_deck(res['battle_data'], *custom_suffix)


def print_deck(res, *custom_suffix, mode=None):
    enemy_id = int(res.get('enemy_id') or -1)
    enemy_name = res['enemy_name'] if ('enemy_name' in res) else '__UNNAMED__'
    enemy_size = int(res.get('eds') or 1000)
    host_size = int(res.get('hds') or 1000)
    enemy_udb_entry = user_db.id2entry[enemy_id] if (enemy_id in user_db.id2entry) else None
    end_time = int(res.get('end_time') or time.time())
    winner = str(res['winner']).lower() in ('1', 'true') if res.get('winner') is not None else None
    rewards_list = res['rewards'] if ('rewards' in res) else None
    host_is_attacker = str(res['host_is_attacker']).lower() in ('1', 'true')
    commander = res.get('defend_commander' if host_is_attacker else 'attack_commander')
    if not commander or not isinstance(res.get('card_map'), dict):
        print("Incomplete deck data")
        return
    enemy_commander_id = int(commander)
    card_map = dict((int(k), int(v)) for (k, v) in res['card_map'].items())
    is_attacker_card = lambda x: 1 <= x <= 50
    is_attacker_fort = lambda x: 51 <= x < 100
    is_defender_card = lambda x: 101 <= x <= 150
    is_defender_fort = lambda x: 151 <= x < 200
    is_attacker_both = lambda x: is_attacker_card(x) or is_attacker_fort(x)
    is_defender_both = lambda x: is_defender_card(x) or is_defender_fort(x)
    enemy_predicate = is_defender_both if host_is_attacker else is_attacker_both
    enemy_card_predicate = is_defender_card if host_is_attacker else is_attacker_card
    enemy_fort_predicate = is_defender_fort if host_is_attacker else is_attacker_fort
    enemy_card_id_to_count = {}
    enemy_forts = []
    enemy_played_cards_count = 0
    for (card_uid, card_id) in card_map.items():
        if not enemy_predicate(card_uid):
            continue
        if enemy_card_predicate(card_uid):
            if card_id in enemy_card_id_to_count:
                enemy_card_id_to_count[card_id] += 1
            else:
                enemy_card_id_to_count[card_id] = 1
        elif enemy_fort_predicate(card_uid):
            enemy_forts.append(card_id)
        else:
            pass # TODO notice?

        if not enemy_fort_predicate(card_uid):
            enemy_played_cards_count += 1

    # determine game type
    game_type = 'Arena'
    pvp_points = None
    if not host_is_attacker:
        game_type = 'Unknown'
        if rewards_list is not None:
            for rewards in rewards_list:
                if 'pvp_points' in rewards:
                    pvp_points = int(rewards['pvp_points'])
                    game_type = 'Brawl'
                    break
                if 'war_points' in rewards:
                    game_type = 'GW'
                if 'conquest_influence' in rewards:
                    game_type = 'CQ'

    if mode:
        game_type = {'arena': 'Arena', 'brawl': 'Brawl', 'war': 'GW'}[mode]

    # deck header
    enemy_guild_name = enemy_udb_entry and enemy_udb_entry.guild_name or '__UNKNOWN__'
    out = ''
    fmt_name = lambda n: re.sub(r'(?a)[^\w]', '_', n)
    if config.getboolean('CORE', 'output_game_type', fallback=False):
        out += game_type + '.'
    if config.getboolean('CORE', 'output_timestamp', fallback=False):
        out += time.strftime('%Y%m%d', time.localtime(end_time)) + '.'
    if config.getboolean('CORE', 'output_winlose', fallback=False):
        if winner is not None:
            out += 'Win.' if winner else 'Lose.'
        else:
            out += 'BIP.' # Battle In Progress
    if config.getboolean('CORE', 'output_pvp_points', fallback=False):
        if pvp_points is not None:
            out += 'pvp{:02d}.'.format(pvp_points)
    if config.getboolean('CORE', 'output_hds', fallback=False):
        out += 'hds{:02d}.'.format(host_size)
    if config.getboolean('CORE', 'output_eds', fallback=False):
        out += 'eds{:02d}.'.format(enemy_size)
    if config.getboolean('CORE', 'output_guild', fallback=False):
        out += fmt_name(enemy_guild_name) + '.'
    out += fmt_name(enemy_name)
    if config.getboolean('CORE', 'output_missing', fallback=False):
        missing_cards = enemy_size - enemy_played_cards_count
        if (missing_cards > 0):
            out += '.m{}'.format(missing_cards)
    if custom_suffix:
        out += '.' + '.'.join(fmt_name(x) for x in custom_suffix)
    out += ': '

    # append commander
    out += getCardNameById(enemy_commander_id)

    # append forts
    for card_id in enemy_forts:
        out += ', ' + getCardNameById(card_id)

    # append cards
    card_ids_ordered = list(enemy_card_id_to_count.keys())
    sort_key = (lambda cid: getCardNameById(cid)) if config.getboolean('CORE', 'sort_cards_by_name', fallback=False) else (lambda cid: cid)
    card_ids_ordered.sort(reverse=False, key=sort_key)
    for card_id in card_ids_ordered:
        count = enemy_card_id_to_count[card_id]
        out += ', ' + getCardNameById(card_id)
        if (count > 1):
            out += ' #' + str(count)

    print('Grabbed deck: ' + out)

def event_energy(data):
    if not isinstance(data, dict):
        return "?"
    energy = data.get("energy", data)
    if isinstance(energy, dict):
        current = energy.get("battle_energy")
        maximum = energy.get("max_battle_energy")
    else:
        current = energy
        maximum = data.get("max_battle_energy")
    if not str(current).isdecimal():
        return "?"
    return f"{current}/{maximum}" if str(maximum).isdecimal() else str(current)


def active_events(events):
    now = int(time.time())

    def active(event):
        if not isinstance(event, dict) or not event:
            return False
        try:
            start = int(event.get("start_time") or 0)
            end = int(event.get("end_time") or 0)
        except (TypeError, ValueError):
            return False
        return start <= now and (not end or now < end)

    brawl = events.get("active_brawl_data")
    if active(brawl):
        yield "Brawl", brawl, events.get("player_brawl_data")
    war = events.get("active_war_event")
    if active(war):
        yield "Guild War", war, events.get("faction_war")
    conquest = events.get("conquest_data")
    if active(conquest):
        yield "Conquest", conquest, conquest.get("user_conquest_data")
    raids = events.get("current_raids")
    info = events.get("raid_info")
    if isinstance(raids, dict):
        for raid_id, raid in raids.items():
            player = info.get(raid_id) if isinstance(info, dict) else None
            if isinstance(player, dict) and str(player.get("status", 0)) != "0":
                continue
            if active(raid):
                yield "Raid", raid, player


def status(client):
    ud = client.lastUserData
    print(f' << player [{ud.get("name", "?")}] Lv. {ud.get("level", "?")} >>')
    print(f' * Gold: {ud.get("money", "?")}')
    print(f' * Energy: {ud.get("energy", "?")}')
    print(f' * Stamina: {ud.get("stamina", "?")}')
    print(f' * SP: {ud.get("salvage", "?")}')
    events = list(active_events(client.lastEventData))
    if not events:
        print(" * No active events.")
    for kind, event, player in events:
        name = event.get("name")
        title = f"{kind} ({name})" if name and name != kind else kind
        print(f" * {title} - Energy: {event_energy(player)}")


CLAIM_METHODS = {
    "brawl": "claimBrawlRewards",
    "war": "claimFactionWarRewards",
    "conquest": "claimConquestReward",
    "raid": "claimRaidReward",
}


def claim_rewards(client, event):
    if event not in CLAIM_METHODS and event != "all":
        raise ApiError("Usage: claim <all|brawl|war|raid|conquest>")

    def collect(label, method, **params):
        try:
            reply = client.battle_request(method, **params)
            cards = reply.get("new_cards_data") or reply.get("new_cards")
            items = reply.get("new_items")
            if not cards and not items and str(reply.get("result")).lower() not in ("1", "true"):
                raise ApiError("Reward not confirmed")
            print(f"{label}: reward claimed")
            if cards:
                print(f"  Cards: {cards}")
            if items:
                print(f"  Items: {items}")
        except (ApiError, urllib3.exceptions.HTTPError, OSError, ValueError) as error:
            if event != "all" and event != "raid":
                raise
            print(f"{label}: {error}")
            return False
        return True

    for kind, method in CLAIM_METHODS.items():
        if event not in ("all", kind):
            continue
        if kind != "raid":
            collect(kind, method)
            continue
        raids = client.battle_request("getRaidInfo").get("raid_info") or {}
        if not isinstance(raids, dict):
            raise ApiError("Unexpected raid_info response")
        pending = [rid for rid, info in raids.items()
                   if isinstance(info, dict) and str(info.get("claimed_rewards")).lower() in ("0", "false")]
        if not pending:
            print("raid: no unclaimed rewards")
        failed = 0
        for rid in pending:
            if not collect(f"raid #{rid}", method, raid_id=rid):
                failed += 1
        if failed and event == "raid":
            raise ApiError(f"{failed} raid claim(s) not confirmed")


def run_command(client, words):
    command = words[0].lower()
    if command in ("init", "status") and len(words) == 1:
        if command == "init" or client.lastEventData is None or not client.lastUserData:
            client.getUserAccount()
            state = client.runInit()
            if not state or not state.get("user_data"):
                raise ApiError("Could not load account status")
        status(client)
    elif command == "claim":
        claim_rewards(client, words[1].lower() if len(words) == 2 else "")
    elif command in CLAIM_METHODS and words[1:] == ["claim"]:
        claim_rewards(client, command)
    elif command == "upgrade" and words[1:] in (["deck"], ["deck", "preview"]):
        upgrade_deck(client, preview=len(words) == 3)
    elif command == "fuse" and words[1:] in (["deck"], ["deck", "preview"]):
        fuse_deck(client, preview=len(words) == 3)
    elif command == "arena" and len(words) == 2 and words[1].lower() == "refresh":
        doHuntAndEnrichUserDb(client, refresh=True)
    elif command == "brawl" and len(words) == 2 and words[1].lower() == "rank":
        show_brawl_rank(client)
    elif command == "brawl" and len(words) == 2 and words[1].lower() == "all":
        play_all_brawl(client)
    elif command in ("arena", "war", "brawl"):
        selection = None
        if len(words) > 1:
            if command == "brawl" or len(words) != 2 or not re.fullmatch(r"[1-9][0-9]*", words[1]):
                raise ApiError("Expected arena [refresh|target_user_id], brawl [all|rank] or war [slot_id]")
            selection = int(words[1])
        play_battle(client, command, selection)
    elif command == "grab":
        doGrabLastDeck(client, *words[1:])
    elif command == "hunt" and len(words) == 1:
        doHuntAndEnrichUserDb(client)
    elif words == ["help"]:
        parser.print_help()
    else:
        raise ApiError("Commands: init, status, claim <all|brawl|war|raid|conquest>, upgrade deck [preview], fuse deck [preview], hunt, grab, arena [refresh|target_user_id], brawl [all|rank], war [slot_id], exit")


def execute(client, words):
    try:
        run_command(client, words)
    except (ApiError, urllib3.exceptions.HTTPError, OSError, ValueError, KeyError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


## configure readline

_win32 = False
if sys.platform == 'win32':
    _win32 = True
    import pyreadline3 as readline
else:
    import readline

histfile = os.path.join(os.path.expanduser('~'), '.tu_deck_grabber_history')
if os.path.exists(histfile):
    readline.read_history_file(histfile)
if not _win32:
    readline.set_history_length(1000)
    atexit.register(readline.write_history_file, histfile)


##
##  Command Handlers
##

_cn = getCardNameByIdWithIdPrefix

def _find_cards_generator(name_or_regex: str, extra_predicate = None):
    if re.match(r'^/.+/$', name_or_regex):
        pattern_regex = re.compile(name_or_regex[1:-1])
        pattern_pred = lambda c: pattern_regex.match(c['full_name']) and c['maxed']
    else:
        pattern_pred = lambda c: c['full_name'] == name_or_regex
    if (extra_predicate is not None):
        old_pred = pattern_pred
        pattern_pred = lambda c: old_pred(c) and extra_predicate(c)
    for c_id, c in id_to_cards.items():
        if pattern_pred(c):
            yield (c_id, c)
    return

BASE_CARD_SETS = {1, 1000, 2500}


def eligible_deck_cards(deck):
    for key, quantity in deck['cards'].items():
        cid = int(key)
        card = id_to_cards.get(cid)
        if not card:
            print(f"Skip #{cid}: missing card XML")
            continue
        if not card.get('orig_set') or card['orig_set'] in BASE_CARD_SETS or card['set'] in BASE_CARD_SETS:
            continue
        yield cid, int(quantity)


def deck_fusion_plan(deck, decks, inventory):
    # A copy can be shared by multiple decks. Keep the highest count required
    # by any other deck, and reserve every unchanged slot in this one.
    for cid, quantity in eligible_deck_cards(deck):
        key = str(cid)
        card = id_to_cards[cid]
        targets = [target for target in fusion_into_cards.get(cid, [])
                   if target in id_to_cards
                   and id_to_cards[target]['fusion'] == card['fusion'] + 1
                   and len(fusion_from_cards[target]) == 1]
        if len(targets) != 1:
            continue
        target = targets[0]
        cost = fusion_from_cards[target][cid]
        if cost < 2:
            continue
        other = max((int((d.get('cards') or {}).get(key, 0))
                     for d in decks.values() if d is not deck), default=0)
        owned = int(inventory.get(key, {}).get('num_owned') or 0)
        for remaining in range(int(quantity), 0, -1):
            if owned - cost < max(other, remaining - 1):
                break
            yield cid, target, cost, owned - cost < remaining
            owned -= cost


def load_active_deck(client):
    if not id_to_cards or not fusion_from_cards:
        raise ApiError("Mount cards_section_*.xml and fusion_recipes_cj2.xml (see README)")
    state = client.battle_request("init")
    decks = state.get('user_decks') or {}
    deck_id = str((state.get('user_data') or {}).get('active_deck'))
    deck = decks.get(deck_id) if isinstance(decks, dict) else None
    if not deck or not deck.get('cards') or not state.get('user_cards'):
        raise ApiError("Missing active deck or inventory")
    return state, deck_id, deck


def upgrade_deck(client, preview=False):
    path = os.path.join(os.path.expanduser(XML_DIR), 'levels.xml')
    try:
        levels = ElementTree.parse(path)
    except (OSError, ElementTree.ParseError) as error:
        raise ApiError(f"Cannot load {path}: {error}") from error
    costs = {(int(row.findtext('rarity')), int(row.findtext('level'))): int(row.findtext('sp_cost'))
             for row in levels.findall('card_level') if row.findtext('sp_cost')}
    state, deck_id, deck = load_active_deck(client)
    sp = int(state['user_data']['salvage'])
    steps = 0
    print(f"Deck #{deck_id}: {sp} SP" + (" (preview)" if preview else ""))
    for source, count in eligible_deck_cards(deck):
        for _ in range(count):
            cid = source
            while 'next_id' in id_to_cards[cid]:
                card = id_to_cards[cid]
                target = card['next_id']
                cost = costs.get((card['rarity'], card['level']))
                if not cost or target not in id_to_cards:
                    print(f"Skip {_cn(cid)}: missing level data")
                    break
                if sp < cost:
                    print(f"Skip {_cn(cid)}: need {cost} SP, have {sp}")
                    break
                if preview:
                    sp -= cost
                else:
                    reply = client.upgradeCard(cid, in_deck=True)
                    balance = (reply.get('user_data') or {}).get('salvage')
                    if (str(reply.get('result')).lower() not in ('1', 'true')
                            or not str(balance).isdecimal() or int(balance) >= sp):
                        raise ApiError(f"Cannot confirm upgrade of {_cn(cid)}. Refresh with init.")
                    sp = int(balance)
                print(f"  {_cn(cid)} => {_cn(target)} | {sp} SP left")
                steps += 1
                cid = target
    if steps and not preview:
        client.battle_request("init")
    print(f"{steps} upgrade(s), {sp} SP left")


def fuse_deck(client, preview=False):
    state, deck_id, deck = load_active_deck(client)
    decks = state['user_decks']
    plan = list(deck_fusion_plan(deck, decks, state['user_cards']))
    print(f"Deck #{deck_id}: {len(plan)} available fusion(s)")
    cards = [int(cid) for cid, count in deck['cards'].items() for _ in range(int(count))]

    def save(ids):
        reply = client.setDeckCards(int(deck_id), int(deck.get('dominion_id') or 0),
                                    int(deck['commander_id']), ids)
        if not reply or str(reply.get('result')).lower() not in ('1', 'true'):
            raise ApiError(f"Check deck #{deck_id}. Expected cards: {ids}")

    for source, target, cost, release in plan:
        print(f"  {cost} x {_cn(source)} => {_cn(target)}")
        if preview:
            continue
        slot = cards.index(source)
        # Release only the copy needed by this recipe. Restore the slot if
        # the server refuses the fusion.
        if release:
            save(cards[:slot] + cards[slot + 1:])
        try:
            reply = client.fuseCard(target)
            if not reply or str(reply.get('result')).lower() not in ('1', 'true'):
                raise ApiError(f"Could not confirm fusion of {_cn(target)}")
        except Exception:
            if release:
                save(cards)
            raise
        cards[slot] = target
        save(cards)
    if plan and not preview:
        client.battle_request("init")
        print(f"Updated deck #{deck_id}.")


def cmd_fuse(client, args):
    if (len(args) < 2):
        print('USAGE: fuse <"Card Name"|id> [in-deck] or fuse deck [preview]')
        return
    g = _find_cards_generator(args[1]) # find cards by name or /regex/
    c_id, c = next(g, (None, None))
    if (c_id is None):
        print(f'No such card: name "{args[1]}"')
        return
    if (c_id not in id_to_cards):
        print(f'No such card: id={args[1]}')
        return
    in_deck = ('in-deck' in args)
    def up_or_fuse(target_cid: int, dep_list: List[int]):
        target = id_to_cards[target_cid]
        #print(f'DEBUG: up-or-fuse [{target_cid}] {target["full_name"]}')
        is_neocyte_dual = (target_cid == 42745)
        # is target non-1st level card?
        if (not is_neocyte_dual) and ('prev_id' in target):
            p_id = target['prev_id']
            def _up(x_id):
                sxid = str(x_id)
                if (sxid not in client.lastUserCards):
                    return None
                if (int(client.lastUserCards[sxid]['num_owned'] or 0) < 1):
                    return None
                print(f'Upgrade card: {_cn(x_id)} => {_cn(target_cid)}')
                rsp = client.upgradeCard(x_id, in_deck = in_deck)
                if (not rsp):
                    print(f'ERROR: failed to upgrade {_cn(x_id)} (deps: {dep_list})')
                    return None
                print('SP: {}'.format(rsp['user_data']['salvage']))
                return x_id
            if _up(p_id):
                return p_id
            if (not up_or_fuse(p_id, dep_list)):
                return None
            if _up(p_id):
                return p_id
            print(f'WARN: not enough resources to build {target["full_name"]} (deps: {dep_list})')
            return None
        # it's 1st level, check fusion receipt
        else:
            if (not is_neocyte_dual) and (target['low_id'] != target_cid):
                print(f'ERROR: DB: is not low level id: {_cn(target_cid)} (deps: {dep_list})')
                return None
            from_cards = fusion_from_cards.get(target_cid, None)
            if (not from_cards):
                print(f'ERROR: No owned card {_cn(target_cid)} (deps: {dep_list})')
                return None
            from_cids = []
            for d_id, count in from_cards.items():
                sdid = str(d_id)
                from_cids += [d_id,] * count
                xcnt = int(client.lastUserCards[sdid]['num_owned'] or 0) \
                    if (sdid in client.lastUserCards) else 0
                while (xcnt < count):
                    if (not up_or_fuse(d_id, dep_list + [d_id])):
                        return None
                    prev_xcnt = xcnt
                    xcnt = int(client.lastUserCards[sdid]['num_owned'] or 0)
                    if (prev_xcnt == xcnt):
                        print(f'ERROR: num owned is not changed for {sdid} (deps: {dep_list})')
                        return None
            print(f'Fuse card: {from_cids} => {_cn(target_cid)}')
            rsp = client.fuseCard(target_cid)
            return target_cid
    up_or_fuse(c_id, [c_id])
    return

def cmd_deck(client, args):
    if (len(args) < 3):
        print('USAGE: deck <DECK_ID> <"Deck cards"|active|defense>')
        return
    deck_id = int(args[1])
    # set active
    if (args[2].lower() in ('atk', 'attack', 'offense', 'active')):
        rsp = client.setActiveDeck(deck_id)
        if (not rsp):
            print(f'ERROR: could not set active deck id {deck_id}')
        return
    # set defense
    if (args[2].lower() in ('def', 'defense', 'passive')):
        rsp = client.setDefenseDeck(deck_id)
        if (not rsp):
            print(f'ERROR: could not set defense deck id {deck_id}')
        return
    deck_cards = re.split(r'\s*,\s*', args[2])
    commander_id = None
    dominion_id = None
    card_ids = []
    qnt_pattern = re.compile(r'^(?P<name>.+?)\s*#(?P<qnt>\d+)$')
    for cname in deck_cards:
        qnt = 1
        m = qnt_pattern.match(cname)
        if (m):
            cname = m.group('name')
            qnt = int(m.group('qnt'))
        card = getFirstCardByName(cname, None)
        if (not card):
            print(f'ERROR: unknown card name: {cname}')
            return
        cid = card['id']
        if (1000 <= cid < 2000) or (25000 <= cid < 30000):
            if (commander_id is not None):
                print(f'ERROR: commander #1 [{commander_id}] vs #2 [{cid}]')
                return
            if (qnt != 1):
                print(f'ERROR: commander cannot have a quantifier (unless it''s 1)')
                return
            commander_id = cid
        elif (50000 < cid <= 55000):
            if (dominion_id is not None):
                print(f'ERROR: dominion #1 [{dominion_id}] vs #2 [{cid}]')
                return
            if (qnt != 1):
                print(f'ERROR: dominion cannot have a quantifier (unless it''s 1)')
                return
            dominion_id = cid
        else:
            card_ids += [cid,] * qnt
    rsp = client.setDeckCards(deck_id, (dominion_id or 0), (commander_id or 0), card_ids)
    if (not rsp):
        print(f'ERROR: failed to set deck cards')
    return

def cmd_dom(client, args):
    if (len(args) < 3) or (args[1] != 'respec'):
        print('USAGE: dom respec <CARD_ID|alpha|nexus>')
        return
    card_value = args[2].lower()
    def _owned_pred(card):
        sxid = str(card['id'])
        return (sxid in client.lastUserCards) \
            and (int(client.lastUserCards[sxid]['num_owned'] or 0) > 0)
    card_id, g = None, None
    if (card_value == 'alpha'):
        g = _find_cards_generator(r'/^Alpha .*/', _owned_pred)
    elif (card_value == 'nexus'):
        g = _find_cards_generator(r'/.* Nexus$/', _owned_pred)
    elif re.match(r'^\d+$', card_value):
        card_id = int(card_value)
    else:
        # no owned predicate used: user MUST know what he should have exactly
        g = _find_cards_generator(card_value)
    if (g is not None):
        card_id, card = next(g, (None, None))
    if (card_id is None):
        print(f'ERROR: unable to resolve card: {card_value}')
        return
    rsp = client.respecDominionCard(card_id)
    if (not rsp):
        print(f'ERROR: failed to respec dominion')
    return

def cmd_salvage(client, args):
    if (len(args) < 2):
        print('USAGE: salvage <CARD_ID|commons|rares> [COUNT]')
        return
    def _salvage_many(cid, count):
        last_rsp = None
        for i in range(0, count):
            rsp = client.salvageCard(cid)
            if (not rsp):
                card = id_to_cards[cid]
                print(f'ERROR: failed to salvage {_cn(cid)}')
                break
            last_rsp = rsp
        if (last_rsp):
            print('SP: {}'.format(last_rsp['user_data']['salvage']))
    if (args[1] == 'commons'):
        rsp = client.salvageL1CommonCards()
        if (not rsp):
            print(f'ERROR: failed to salvage L1 common cards')
            return
        print('SP: {}'.format(rsp['user_data']['salvage']))
    elif (args[1] == 'rares'):
        rsp = client.salvageL1RareCards()
        if (not rsp):
            print(f'ERROR: failed to salvage L1 rare cards')
            return
        print('SP: {}'.format(rsp['user_data']['salvage']))
    elif (args[1] == 'epics'):
        limit = 100 if (len(args) < 3) else int(args[2])
        for scid, obj in client.lastUserCards.items():
            owned = int(obj['num_owned'] or 0)
            if (owned <= limit):
                continue
            card = id_to_cards[int(scid)]
            if (card['rarity'] != 3):
                continue
            count = owned - limit
            print(f'Salvage [{scid}] {card["full_name"]} x {count} ({owned} -> {limit})')
            _salvage_many(card['id'], count)
    elif re.match(r'^\d+$', args[1]):
        cid = int(args[1])
        count = 1 if (len(args) < 3) else int(args[2])
        _salvage_many(cid, count)
    else:
        print(f'ERROR: salvage: unknown command: {args[1]}')
    return

def cmd_buyback(client, args):
    if (len(args) < 2):
        print('USAGE: buyback <CARD_ID> [COUNT]')
        return
    cid = int(args[1])
    count = 1 if (len(args) < 3) else int(args[2])
    rsp = client.buybackCard(cid, count)
    if (not rsp):
        card = id_to_cards.get(cid, None)
        print(f'ERROR: failed to buyback {_cn(cid)}')
        return
    print('SP: {}'.format(rsp['user_data']['salvage']))
    return

def cmd_buy20(client, args) -> int:
    count = 1 if (len(args) < 2) else int(args[1])
    rarity2cid2count = {} # map: rarity -> card_id -> count
    def _collect_rarity_to_count(resp):
        if ('new_cards_data' not in resp):
            print(f'WARN: no new_cards_data in response')
            return
        total_count = 0
        for item in resp['new_cards_data']:
            xid, num = int(item['id']), int(item['number'])
            if (xid not in id_to_cards):
                print(f'WARN: no such card: id={xid}')
                continue
            rkey = id_to_cards[xid]['rarity']
            cid2count = rarity2cid2count.get(rkey, None)
            if (cid2count is None):
                rarity2cid2count[rkey] = cid2count = {xid: num}
            else:
                cid2count[xid] = cid2count.get(xid, 0) + num
            total_count += num
        return total_count
    total_count = 0
    last_rsp = None
    for i in range(0, count):
        rsp = client.buyGold20x()
        if (not rsp):
            print(f'WARN: failed to buy pack 20 cards')
            break
        last_rsp = rsp
        next_pack_count = _collect_rarity_to_count(rsp)
        if (not next_pack_count):
            break
        total_count += next_pack_count
    print(f' >> Total bought {total_count} cards')
    for rid, cid2cnt in rarity2cid2count.items():
        if (rid <= 2): continue
        cnt = sum(cid2cnt.values())
        print(f'   >> {cnt} x {getRarityName(rid)}')
        for cid, cnt in cid2cnt.items():
            cname = id_to_cards[cid]['full_name']
            print(f'     * {cnt} x {cname}')
    if (last_rsp):
        print('SP: {}'.format(last_rsp['user_data']['salvage']))
    return total_count

def cmd_card(client, args):
    if (len(args) < 2):
        print('USAGE: card <ID|"NAME"|"/REGEX/">')
        return
    def showCard(card, with_fusions=True):
        print(' >> Card [{}] {}'.format(card['id'], card['full_name']))
        print('    {} {} {} (set {}{})'.format(
            getFusionName(card['fusion']),
            getRarityName(card['rarity']),
            getFactionName(card['faction']),
            card['set'],
            (', orig set {}'.format(card['orig_set']) if ('orig_set' in card) else '')
        ))
        print('    ATT {} / HP {} / CD {}'.format(card['attack'], card['hp'], card['delay']))
        for s in card['skills']:
            print('      >  ' + formatUnitSkill(s))
        if (with_fusions):
            f_from = fusion_from_cards.get(card['low_id'], None)
            f_into = fusion_into_cards.get(card['top_id'], None)
            if (f_from):
                print('    Fused from:')
                for f_c_id, cnt in f_from.items():
                    print('      > card "{}" x {}'.format(getCardNameById(f_c_id), cnt))
            if (f_into):
                print('    Fuses into:')
                for f_c_id in f_into:
                    print('      > card "{}"'.format(getCardNameById(f_c_id)))
    if re.match(r'^\d+$', args[1]):
        c_id = int(args[1])
        if (c_id not in id_to_cards):
            print('No such card: id=' + args[1])
            return
        showCard(id_to_cards[c_id])
    else:
        for c_id, c in _find_cards_generator(args[1]): # find cards by name or /regex/
            showCard(c)
    return

def cmd_dump(client, args):
    def _show_usage():
        print('USAGE: dump <tuc|tuf|decks|cards|buyback> [PATH_TO_FILE]')
    if (len(args) < 2):
        return _show_usage()
    out_fname = None if (len(args) < 3) else args[2]
    def write_dump(data, append = False):
        if (out_fname):
            mode = append and 'wta' or 'wt'
            w_size = 0
            with open(out_fname, mode) as f:
                w_size = f.write(data)
                f.flush()
            print('done (file: \'{}\', written {} bytes)'.format(out_fname, w_size))
            return
        sys.stdout.write(' --- >> BEGIN DUMP DATA << ---\n')
        sys.stdout.write(data)
        if not data.endswith('\n'):
            sys.stdout.write('\n')
        sys.stdout.write(' --- >> END DUMP DATA << ---\n')
        sys.stdout.flush()
    def write_dump_safe(name, data, append = False):
        try:
            write_dump(data, append=append)
            return True
        except Exception as e:
            print(f'could not dump {name} data: {e}')
            #import traceback
            #traceback.print_exc()
            return False
    if (args[1] == 'tuc'):
        return write_dump_safe(args[1], json.dumps(id_to_cards, indent=2))
    if (args[1] == 'tuf'):
        return write_dump_safe(args[1], {'from': fusion_from_cards, 'into': fusion_into_cards})
    if (args[1] == 'decks'):
        return write_dump_safe(args[1], client.getDecksText())
    if (args[1] == 'cards'):
        return write_dump_safe(args[1], client.getCardsText())
    if (args[1] == 'buyback'):
        return write_dump_safe(args[1], client.getBuybackText())
    return _show_usage()

# command loop
with PoolManager(1,
            timeout = Timeout(connect=15.0, read=20.0, total=30.0),
            retries = Retry(total=3),
            cert_reqs = 'CERT_REQUIRED',
            ca_certs = certifi.where(),
        ) as http:

    client = TUApiClient(http, login)
    if args:
        sys.exit(execute(client, args))

    while True:
        try:
            line = input('{} ~> '.format(login))
        except EOFError:
            print()
            line = None
        if line is None:
            break
        elif not line:
            continue
        args = []
        line = line.strip() + ' '
        word = None
        quote = False
        esc = False
        for c in line:
            if not esc:
                if c == '\\':
                    esc = True
                    continue
                if c == ' ' and not quote:
                    if word:
                        args.append(word)
                        word = None
                    continue
                if c == '"':
                    quote = not quote
                    continue
            else:
                esc = False
            if not quote:
                c = c.lower()
            word = word + c if word else c
        try:
            if not args:
                continue
            if (args[0] in ('init', 'status', 'upgrade', 'arena', 'claim', 'help')
                    or args[0] in CLAIM_METHODS or args[:2] == ['fuse', 'deck']):
                execute(client, args)
                continue
            if (args[0] in ('exit', 'quit')):
                break
            elif (args[0] == 'grab'):
                doGrabLastDeck(client, *args[1:])
            elif (args[0] == 'hunt'):
                doHuntAndEnrichUserDb(client)
            elif (args[0] == 'fuse'):
                cmd_fuse(client, args)
            elif (args[0] == 'salvage'):
                cmd_salvage(client, args)
            elif (args[0] == 'buyback'):
                cmd_buyback(client, args)
            elif (args[0] == 'buy20'):
                cmd_buy20(client, args)
            elif (args[0] == 'card'):
                cmd_card(client, args)
            elif (args[0] == 'dump'):
                cmd_dump(client, args)
            elif (args[0] == 'deck'):
                cmd_deck(client, args)
            elif (args[0] == 'dom'):
                cmd_dom(client, args)
            else:
                print(
                    f'ERROR: unknown command: {line} (supported: '
                    f'[ init | status | claim <all|brawl|war|raid|conquest> | grab | hunt | upgrade | fuse | salvage | buyback | buy20 '
                    f'| card | dump | deck | dom | arena [refresh|target_user_id] | brawl [all|rank] | war | help | exit/quit ])')
        except Exception as e:
            print(f'ERROR: failed processing command {args[0]}: {e}')
            import traceback
            traceback.print_exc()
