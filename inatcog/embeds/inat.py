"""Module to handle iNat embed concerns."""

import contextlib
import copy
from io import BytesIO
import logging
import re
from typing import Optional, Union
from urllib.parse import parse_qs, urlsplit

import discord
from discord import DMChannel, File
from dronefly.core.constants import RANK_LEVELS
from dronefly.core.formatters.constants import WWW_BASE_URL
from dronefly.core.formatters.generic import (
    escape_markdown,
    format_taxon_name,
    ObservationFormatter,
    QualifiedTaxonFormatter,
    TaxonFormatter,
)
from dronefly.core.utils import obs_url_from_v1
from dronefly.core.models.project import UserProject
from dronefly.core.parsers.constants import GROUP_TAXON_IDS, taxon_group_members
from dronefly.core.parsers.url import (
    MARKDOWN_LINK,
    PAT_OBS_LINK,
    PAT_OBS_QUERY,
    PAT_SELECTED_OBS_LINK,
    PAT_SELECTED_OBS_QUERY_LINK,
    PAT_TAXON_LINK,
)
from dronefly.core.query.query import EMPTY_QUERY, Query, QueryResponse, TaxonQuery
from dronefly.discord.embeds import (
    format_taxon_names_for_embed,
    make_image_embed,
    make_taxa_embed,
    MAX_EMBED_DESCRIPTION_LEN,
    MAX_EMBED_FILE_LEN,
)
from pyinaturalist.constants import ROOT_TAXON_ID
from pyinaturalist.models import Taxon
from redbot.core.commands import BadArgument, Context

from ..embeds.common import make_embed
from ..interfaces import MixinMeta
from ..maps import INatMapURL
from ..taxa import (
    format_place_taxon_counts,
    format_user_taxon_counts,
    get_taxon,
    TAXON_COUNTS_HEADER,
    TAXON_COUNTS_HEADER_PAT,
    TAXON_PLACES_HEADER,
    TAXON_PLACES_HEADER_PAT,
    TAXON_NOTBY_HEADER,
    TAXON_NOTBY_HEADER_PAT,
    TAXON_IDBY_HEADER,
    TAXON_IDBY_HEADER_PAT,
)
from ..utils import get_lang

logger = logging.getLogger("red.dronefly." + __name__)

HIERARCHY_PAT = re.compile(r".*?(?=>)", re.DOTALL)
NO_TAXONOMY_PAT = re.compile(r"(\n__.*)?$", re.DOTALL)
SHORT_DATE_PAT = re.compile(
    r"(^.*\d{1,2}:\d{2}(:\d{2})?(\s+(am|pm))?)(.*$)", flags=re.I
)
TAXONOMY_PAT = re.compile(r"in:(?P<taxonomy>.*?(?=\n__.*$)|.*$)", re.DOTALL)

OBS_ID_PAT = re.compile(r"\(.*/observations/(?P<obs_id>\d+).*?\)")
PLACE_ID_PAT = re.compile(
    r"\n\[[0-9, \(\)]+\]\(.*?[\?\&]place_id=(?P<place_id>\d+).*?\)"
)
UNOBSERVED_BY_USER_ID_PAT = re.compile(
    r"\n\[[0-9, \(\)]+\]\(.*?[\?\&]unobserved_by_user_id=(?P<unobserved_by_user_id>\d+).*?\)",
)
ID_BY_USER_ID_PAT = re.compile(
    r"\n\[[0-9, \(\)]+\]\(.*?[\?\&]ident_user_id=(?P<ident_user_id>\d+).*?\)",
)
USER_ID_PAT = re.compile(r"\n\[[0-9 \(\)]+\]\(.*?[\?\&]user_id=(?P<user_id>\d+).*?\)")

# pylint: disable=no-member, assigning-non-slot
# - See https://github.com/PyCQA/pylint/issues/981


class INatEmbed(discord.Embed):
    """Base class for INat embeds."""

    taxon_url: str = None
    obs_url: str = None
    taxonomy: str = None
    params: dict = {}

    @classmethod
    def from_discord_embed(cls, embed: discord.Embed):
        """Create an iNat embed from a discord.Embed."""
        return cls.from_dict(embed.to_dict())

    @classmethod
    def from_dict(cls, data: dict):
        """Create an iNat embed from a dict."""
        inat_embed = super(cls, INatEmbed).from_dict(data)
        inat_embed.obs_url = inat_embed.get_observations_url()
        inat_embed.taxon_url, taxon_id = inat_embed.get_taxon_url()
        inat_embed.taxonomy = inat_embed.get_taxonomy()
        inat_embed.params = inat_embed.get_params(taxon_id)
        return inat_embed

    def __init__(self):
        super().__init__()
        self.obs_url = self.get_observations_url()
        self.taxon_url, taxon_id = self.get_taxon_url()
        self.taxonomy = self.get_taxonomy()
        self.params = self.get_params(taxon_id)

    def get_observations_url(self):
        """Return observation(s) url, if present.

        1. Selected observations query or link to individual observation in a list
           take precedence
        2. Otherwise, the url of the embed, if it is an obs query or obs link
        3. Finally, look for an observations search link or single observation
           link anywhere in the description

        The first of these 3 cases to return an observations query or single observation
        link will be considered the link that best describes what the embed is about.
        """
        if self.description:
            mat_selected_query = re.search(
                PAT_SELECTED_OBS_QUERY_LINK, self.description
            )
            if mat_selected_query:
                return mat_selected_query["url"]
            mat_selected_single_obs = re.search(PAT_SELECTED_OBS_LINK, self.description)
            if mat_selected_single_obs:
                return mat_selected_single_obs["url"]
        if self.url:
            if re.match(PAT_OBS_QUERY, self.url):
                return self.url
            if re.match(PAT_OBS_LINK, self.url):
                return self.url
        if self.description:
            # Could be observations search, e.g. first link in description
            # of a taxon display. PAT_OBS_QUERY is greedy so cannot be used
            # against description! Match the first link first, and then the
            # obs query within it.
            mat_first_link = (
                re.search(MARKDOWN_LINK, self.description) if self.description else None
            )
            if mat_first_link:
                mat = re.search(PAT_OBS_QUERY, mat_first_link["url"])
                if mat:
                    return mat["url"]
            mat_single_obs = re.search(PAT_OBS_LINK, self.description)
            if mat_single_obs:
                return mat_single_obs["url"]
        return None

    def get_taxon_url(self):
        """Return taxon url and the taxon_id in it, if present."""
        if self.url:
            mat = re.match(PAT_TAXON_LINK, self.url)
            if mat:
                return (mat["url"], mat["taxon_id"])
        if self.description:
            mat_taxon = re.search(PAT_TAXON_LINK, self.description)
            if mat_taxon:
                return (mat_taxon["url"], mat_taxon["taxon_id"])
        return (None, None)

    def get_taxonomy(self):
        """Return taxonomy for the embed."""
        if not self.description:
            return ""
        mat = re.search(TAXONOMY_PAT, self.description)
        if mat:
            return mat["taxonomy"]
        return ""

    def get_params(self, taxon_id=None):
        """Return recognized params for the embed."""
        url = self.obs_url or self.taxon_url or self.url
        if self.params or not url:
            return self.params

        params = parse_qs(urlsplit(url).query)
        # TODO: we should leave these as-is and use urlencode with doseq=True
        # instead to put the URL back together later
        new_params = {key: ",".join(params[key]) for key in params}
        if taxon_id:
            new_params["taxon_id"] = taxon_id
        return new_params

    def inat_content_as_dict(self):
        """Return iNat content from embed as dict."""
        content = dict()
        content["listed_id_by_user_ids"] = self.listed_id_by_user_ids()
        content["listed_not_by_user_ids"] = self.listed_not_by_user_ids()
        content["listed_place_ids"] = self.listed_place_ids()
        content["listed_user_ids"] = self.listed_user_ids()
        content["listed_observation_ids"] = self.listed_observation_ids()
        content["place_id"] = self.place_id()
        content["taxon_id"] = self.taxon_id()
        content["user_id"] = self.user_id()
        content["unobserved_by_user_id"] = self.unobserved_by_user_id()
        content["not_user_id"] = self.not_user_id()
        content["ident_user_id"] = self.ident_user_id()
        content["project_id"] = self.project_id()
        content["taxon_url"] = self.taxon_url
        content["obs_url"] = self.obs_url
        content["params"] = self.params
        content["taxonomy"] = self.taxonomy
        content["query"] = str(self.query())
        content["added_on"] = self.added_on()
        content["added_d1"] = self.added_d1()
        content["added_d2"] = self.added_d2()
        content["obs_on"] = self.obs_on()
        content["obs_d1"] = self.obs_d1()
        content["obs_d2"] = self.obs_d2()
        content["per"] = None
        content["sort_by"] = None
        content["order"] = None
        return content

    def query(self, query: Query = EMPTY_QUERY):  # Query
        """Produce a query from embed, merging new query if given."""

        main = None
        ancestor = None
        logger.debug("query.main = %r", query.main)
        if query.main and query.main.terms:
            main = query.main
            ancestor = query.ancestor
        elif group_name := self.taxon_group():
            main = TaxonQuery(terms=[group_name])
        elif self.taxon_id():
            main = TaxonQuery(taxon_id=self.taxon_id())
        user = query.user or self.user_id()
        id_by = query.id_by or self.ident_user_id()
        unobserved_by = query.unobserved_by or self.unobserved_by_user_id()
        except_by = query.except_by or self.not_user_id()
        place = query.place or self.place_id()
        project = query.project or self.project_id()
        controlled_term = query.controlled_term or self.controlled_term()
        # TODO: support storing these in the embed and reading them out to
        # merge with the query
        per = query.per
        sort_by = query.sort_by
        order = query.order
        # If the query contains any date selectors, they supersede any that the
        # embed may have had (i.e. mixing and matching different date selectors
        # from the the base query and new query are likely not what the user meant)
        if (
            query.added_on
            or query.added_d1
            or query.added_d2
            or query.obs_on
            or query.obs_d1
            or query.obs_d2
        ):
            added_on = query.added_on
            added_d1 = query.added_d1
            added_d2 = query.added_d2
            obs_on = query.obs_on
            obs_d1 = query.obs_d1
            obs_d2 = query.obs_d2
        else:
            added_on = self.added_on()
            added_d1 = self.added_d1()
            added_d2 = self.added_d2()
            obs_on = self.obs_on()
            obs_d1 = self.obs_d1()
            obs_d2 = self.obs_d2()
        query = Query(
            main=main,
            ancestor=ancestor,
            user=user,
            id_by=id_by,
            unobserved_by=unobserved_by,
            except_by=except_by,
            place=place,
            project=project,
            controlled_term=controlled_term,
            added_on=added_on,
            added_d1=added_d1,
            added_d2=added_d2,
            obs_on=obs_on,
            obs_d1=obs_d1,
            obs_d2=obs_d2,
            per=per,
            sort_by=sort_by,
            order=order,
        )
        return query

    def has_users(self):
        """Embed has a user counts table."""
        return bool(re.search(TAXON_COUNTS_HEADER_PAT, self.description or ""))

    def has_id_by_users(self):
        """Embed has an id by user counts table."""
        return bool(re.search(TAXON_IDBY_HEADER_PAT, self.description or ""))

    def has_not_by_users(self):
        """Embed has a not by user counts table."""
        return bool(re.search(TAXON_NOTBY_HEADER_PAT, self.description or ""))

    def has_observations(self):
        """Embed has listed observations (e.g. from `[p]search obs`)."""
        return bool(re.search(OBS_ID_PAT, self.description or ""))

    def has_places(self):
        """Embed has a place counts table."""
        # prevent misdetect as 'not by' (unobserved_by_user_id=# can have a place filter applied)
        return bool(re.search(TAXON_PLACES_HEADER_PAT, self.description or ""))

    def listed_id_by_user_ids(self):
        """Return listed users, if present."""
        if not self.has_id_by_users():
            return None

        return [int(id) for id in re.findall(ID_BY_USER_ID_PAT, self.description)]

    def listed_not_by_user_ids(self):
        """Return listed users, if present."""
        if not self.has_not_by_users():
            return None

        return [
            int(id) for id in re.findall(UNOBSERVED_BY_USER_ID_PAT, self.description)
        ]

    def listed_observation_ids(self):
        """Return listed observations, if present."""
        if not self.has_observations():
            return None

        return [int(id) for id in re.findall(OBS_ID_PAT, self.description)]

    def listed_place_ids(self):
        """Return listed places, if present."""
        if not self.has_places():
            return None

        return [int(id) for id in re.findall(PLACE_ID_PAT, self.description)]

    def listed_user_ids(self):
        """Return listed users, if present."""
        if not self.has_users():
            return None

        return [int(id) for id in re.findall(USER_ID_PAT, self.description)]

    def place_id(self):
        """Return place_id(s) from embed, if present."""
        place_id = self.params.get("place_id")
        return int(place_id) if place_id else None

    def project_id(self):
        """Return project_id(s) from embed, if present."""
        project_id = self.params.get("project_id")
        return int(project_id) if project_id else None

    def taxon_group(self) -> Optional[str]:
        """Return matching virtual taxon group keyword (e.g. 'mothsonly'), if present."""
        if not self.params:
            return None
        includes, excludes = taxon_group_members(self.params)
        if not includes and not excludes:
            return None

        for group_name, members in GROUP_TAXON_IDS.items():
            if includes == members["includes"] and excludes == members["excludes"]:
                return group_name
        return None

    def taxon_id(self):
        """Return taxon_id(s) from embed, if present."""
        taxon_id = self.params.get("taxon_id")
        return int(taxon_id) if taxon_id else None

    def controlled_term(self):
        term_id = self.params.get("term_id")
        if not term_id:
            return None
        term_value_id = self.params.get("term_value_id")
        if not term_value_id:
            return str(term_id)
        return "{} {}".format(term_id, term_value_id)

    def user_id(self):
        """Return user_id(s) from embed, if present."""
        user_id = self.params.get("user_id")
        return int(user_id) if user_id else None

    def obs_on(self):
        """Return obs_on from embed, if present."""
        on = self.params.get("observed_on")
        return [on] if on else None

    def obs_d1(self):
        """Return obs_d1 from embed, if present."""
        d1 = self.params.get("d1")
        return [d1] if d1 else None

    def obs_d2(self):
        """Return obs_d2 from embed, if present."""
        d2 = self.params.get("d2")
        return [d2] if d2 else None

    def added_on(self):
        """Return added_on from embed, if present."""
        added_on = self.params.get("created_on")
        return [added_on] if added_on else None

    def added_d1(self):
        """Return added_d1 from embed, if present."""
        added_d1 = self.params.get("created_d1")
        return [added_d1] if added_d1 else None

    def added_d2(self):
        """Return added_d2 from embed, if present."""
        added_d2 = self.params.get("created_d2")
        return [added_d2] if added_d2 else None

    def unobserved_by_user_id(self):
        """Return unobserved_by_user_id(s) from embed, if present."""
        unobserved_by_user_id = self.params.get("unobserved_by_user_id")
        return int(unobserved_by_user_id) if unobserved_by_user_id else None

    def not_user_id(self):
        """Return not_user_id(s) from embed, if present."""
        not_user_id = self.params.get("not_user_id")
        return int(not_user_id) if not_user_id else None

    def ident_user_id(self):
        """Return ident_user_id(s) from embed, if present."""
        ident_user_id = self.params.get("ident_user_id")
        return int(ident_user_id) if ident_user_id else None


EMOJI = {
    "research": ":white_check_mark:",
    "needs_id": ":large_orange_diamond:",
    "casual": ":white_circle:",
    "fave": ":star:",
    "comment": ":speech_left:",
    "community": ":busts_in_silhouette:",
    "image": ":camera:",
    "sound": ":sound:",
    "ident": ":label:",
}


# Note: Consider broadening scope of module to INatHelpers to encompass things
# like check_taxon_query, or else split to own mixin.
class INatEmbeds(MixinMeta):
    """Provide embeds for iNatCog."""

    def check_taxon_query(self, ctx, query):
        """Check for valid taxon query."""
        if not isinstance(query, Query):
            return
        if not query.main:
            reason = "Query is not for a single taxon.\nPerhaps you meant one of:\n"
            logger.info("check_taxon_query message.content: %s", ctx.message.content)
            if ctx.message.interaction:
                reason += (
                    f"`{ctx.clean_prefix}obs count`\n"
                    f"`{ctx.clean_prefix}obs`\n"
                    f"`{ctx.clean_prefix}obs search`"
                )
            else:
                args = ctx.message.content.split(" ", 1)
                if len(args) == 2:
                    args = " " + args[1]
                else:
                    # guard code: should not happen with message-based command,
                    args = ""
                reason += (
                    f"`{ctx.clean_prefix}tab{args}`\n"
                    f"`{ctx.clean_prefix}obs{args}`\n"
                    f"`{ctx.clean_prefix}search obs{args}`"
                )
            raise BadArgument(reason)

    async def make_last_obs_embed(self, ctx, last):
        """Return embed for recent observation link."""
        if last.obs:
            obs = last.obs
            embed = await self.make_obs_embed(ctx, obs, url=last.url, preview=False)
        else:
            embed = make_embed(url=last.url)
            mat = re.search(PAT_OBS_LINK, last.url)
            obs_id = int(mat["obs_id"])
            logger.debug("Observation not found for link: %d", obs_id)
            embed.title = "No observation found for id: %d (deleted?)" % obs_id

        shared_by = f"· shared {last.ago}"
        if last.name:
            shared_by += f" by @{last.name}"
        embed.description = (
            f"{embed.description}\n\n{shared_by}" if embed.description else shared_by
        )
        return embed

    async def make_map_embed(self, ctx, taxa, missing_taxa=None, lang=None):
        """Return embed for an observation link."""
        lang = await get_lang(ctx)
        title = format_taxon_names_for_embed(
            taxa, with_term=True, names_format="Range map for %s", lang=lang
        )
        inat_map_url = INatMapURL(self.api)
        url = await inat_map_url.get_map_url_for_taxa(taxa)
        embed = make_embed(title=title, url=url)
        if missing_taxa:
            embed.set_footer(
                text=f"Some taxa could not be found and were ignored: {','.join(missing_taxa)}"
            )
        return embed

    @contextlib.asynccontextmanager
    async def sound_message_params(
        self, channel, sounds: list, embed: discord.Embed, index=0
    ):
        """Given a sound URL, yield params to send embed with file (if possible) or just URL."""
        if not sounds:
            yield None
            return
        sound = sounds[index]
        if isinstance(channel, DMChannel):
            url_only = False
            max_embed_file_size = MAX_EMBED_FILE_LEN
        else:
            url_only = not channel.permissions_for(channel.guild.me).attach_files
            # Boosts could make this > default 8M maximum (95% due to overhead)
            max_embed_file_size = channel.guild.filesize_limit * 0.95
        sound_io = None

        async with self.api.session.get(sound.url) as response:
            try:
                filename = response.url.name
                sound_bytes = await response.read()
            except OSError:
                filename = None
                sound_bytes = None

        _embed = make_embed()
        title = "Sound recording"
        if len(sounds) > 1:
            title += f" ({index + 1} of {len(sounds)})"
        if filename:
            title += f": {filename}"
        _embed.title = title
        _embed.url = sound.url
        _embed.set_footer(text=sound.attribution)
        embeds = [embed, _embed]
        _params = {"embeds": embeds}

        if not url_only:
            if len(sound_bytes) <= max_embed_file_size:
                sound_io = BytesIO(sound_bytes)

            if sound_io:
                _params["file"] = File(sound_io, filename=filename)
                yield _params
                sound_io.close()
                return

        yield _params

    async def summarize_obs_spp_counts(self, taxon, obs_args):
        observations = await self.api.get_observations(per_page=0, **obs_args)
        if observations:
            species = await self.api.get_observations(
                "species_counts", per_page=0, **obs_args
            )
            observations_count = observations["total_results"]
            species_count = species["total_results"]
            url = obs_url_from_v1(obs_args)
            species_url = obs_url_from_v1({**obs_args, "view": "species"})
            if taxon and RANK_LEVELS[taxon.rank] <= RANK_LEVELS["species"]:
                summary_counts = f"Total: [{observations_count:,}]({url})"
            else:
                summary_counts = (
                    f"Total: [{observations_count:,}]({url}) "
                    f"Species: [{species_count:,}]({species_url})"
                )
            return summary_counts
        return ""

    async def make_obs_counts_embed(self, query_response: QueryResponse):
        """Return embed for observation counts from place or by user."""
        formatted_counts = ""
        taxon = query_response.taxon
        user = query_response.user
        place = query_response.place
        unobserved_by = query_response.unobserved_by
        id_by = query_response.id_by
        count_args = query_response.obs_args()

        title_query_response = copy.copy(query_response)
        description = ""
        if user or unobserved_by or id_by:
            if user:
                title_query_response.user = None
                header = TAXON_COUNTS_HEADER
            elif unobserved_by:
                user = copy.copy(title_query_response.unobserved_by)
                title_query_response.unobserved_by = None
                header = TAXON_NOTBY_HEADER
            elif id_by:
                user = copy.copy(title_query_response.id_by)
                title_query_response.id_by = None
                header = TAXON_IDBY_HEADER
            formatted_counts = await format_user_taxon_counts(
                self, user, taxon, **count_args
            )
        elif place:
            formatted_counts = await format_place_taxon_counts(
                self, place, taxon, **count_args
            )
            title_query_response.place = None
            header = TAXON_PLACES_HEADER
        summary_counts = ""
        title_query_args = title_query_response.obs_args()
        summary_counts = await self.summarize_obs_spp_counts(taxon, title_query_args)
        if formatted_counts:
            description = f"\n{summary_counts}\n{header}\n{formatted_counts}"
        else:
            description = summary_counts

        title_args = title_query_response.obs_args()
        url = obs_url_from_v1(title_args)
        full_title = f"Observations {title_query_response.obs_query_description()}"
        embed = make_embed(url=url, title=full_title, description=description)
        return embed

    async def format_obs(
        self,
        ctx,
        obs,
        with_description=True,
        with_link=False,
        compact=False,
        with_user=True,
        lang=None,
    ):
        """Format an observation title & description."""

        if lang and obs.taxon:
            taxon = await get_taxon(ctx, obs.taxon.id)
        else:
            taxon = obs.taxon
        taxon_summary = None
        community_taxon = None
        community_taxon_summary = None
        if not compact:
            taxon_summary = await ctx.inat_client.observations.taxon_summary(obs.id)
            if obs.community_taxon_id and obs.community_taxon_id != obs.taxon.id:
                community_taxon = ctx.inat_client.taxa.from_ids(
                    obs.community_taxon_id, limit=1
                ).one()
                community_taxon_summary = (
                    await ctx.inat_client.observations.taxon_summary(
                        obs.id, community=1
                    )
                )
        formatter = ObservationFormatter(
            obs,
            with_description=with_description,
            with_link=with_link,
            compact=compact,
            with_user=with_user,
            taxon=taxon,
            taxon_summary=taxon_summary,
            community_taxon=community_taxon,
            community_taxon_summary=community_taxon_summary,
        )
        return formatter.format(join_title=compact)

    async def make_obs_embed(self, ctx, obs, url, preview: Union[bool, int] = True):
        """Return embed for an observation link."""
        # pylint: disable=too-many-locals

        def format_image_title_url(taxon, obs, num):
            if taxon:
                title = format_taxon_name(taxon)
            else:
                title = "Unknown"
            title += f" (Image {num} of {len(obs.photos)})"
            mat = re.search(r"/photos/(\d+)", obs.photos[num - 1].original_url)
            if mat:
                photo_id = mat[1]
                url = f"{WWW_BASE_URL}/photos/{photo_id}"
            else:
                url = None

            return (title, url)

        embed = make_embed(url=url)

        if obs:
            image_only = False
            error = None
            if preview:
                if isinstance(preview, bool):
                    image_number = 1
                else:
                    image_number = preview
                    image_only = True
                if obs.photos and image_number >= 1 and image_number <= len(obs.photos):
                    image = obs.photos[image_number - 1]
                    embed.set_image(url=image.original_url)
                    embed.set_footer(text=image.attribution)
                else:
                    image_only = False
                    if obs.photos:
                        num = len(obs.photos)
                        error = (
                            f"*Image number out of range; must be between 1 and {num}.*"
                        )
                    else:
                        error = "*This observation has no images.*"

            if image_only:
                title, url = format_image_title_url(obs.taxon, obs, image_number)
                embed.title = title
                embed.url = url
                embed.description = (
                    f"[Observation]({obs.uri}) "
                    f"of [{escape_markdown(obs.taxon.name)}]({obs.taxon.url}) "
                    f"by [{escape_markdown(obs.user.login)}]({obs.user.url})"
                )
            else:
                lang = await get_lang(ctx)
                embed.title, summary = await self.format_obs(
                    ctx, obs, lang=lang, with_link=True
                )
                if error:
                    summary += "\n" + error
                embed.description = summary
        else:
            mat = re.search(PAT_OBS_LINK, url)
            if mat:
                obs_id = int(mat["obs_id"])
                logger.debug("Observation not found for: %s", obs_id)
                embed.title = "No observation found for id: %s (deleted?)" % obs_id
            else:
                # If this happens, it's a bug (i.e. PAT_OBS_LINK should already match)
                logger.error("Not an observation: %s", url)
                embed.title = "Not an observation:"
                embed.description = url

        return embed

    async def make_related_embed(self, ctx, taxa, missing_taxa=None):
        """Return embed for related taxa."""
        lang = await get_lang(ctx)
        names = format_taxon_names_for_embed(
            taxa, with_term=True, names_format="**The taxa:** %s", lang=lang
        )
        taxa_iter = iter(taxa)
        first_taxon = next(taxa_iter)
        if len(taxa) == 1:
            taxon = first_taxon
        else:
            first_taxon_ancestor_ids = first_taxon.ancestor_ids
            first_set = set(first_taxon_ancestor_ids)
            remaining_sets = [set(taxon.ancestor_ids) for taxon in taxa_iter]
            common_ancestors = first_set.intersection(*remaining_sets)

            common_ancestor_indices = [
                first_taxon_ancestor_ids.index(ancestor_id)
                for ancestor_id in common_ancestors
            ]
            if not common_ancestor_indices:
                taxon = await get_taxon(ctx, ROOT_TAXON_ID)
            else:
                common_ancestor_id = first_taxon_ancestor_ids[
                    max(common_ancestor_indices)
                ]
                taxon = await get_taxon(ctx, common_ancestor_id)

        description = (
            f"{names}\n**are related by {taxon.rank}**: "
            f"{format_taxon_name(taxon, lang=lang)}\n\n"
            f"[Species observations]({WWW_BASE_URL}/observations"
            f"?taxon_ids={','.join([str(t.id) for t in taxa])}&view=species)"
        )
        embed = make_embed(title="Closest related taxon", description=description)
        if missing_taxa:
            embed.set_footer(
                text=f"Some taxa could not be found and were ignored: {','.join(missing_taxa)}"
            )
        return (taxon, embed)

    async def get_image_embed(self, ctx, taxon, index=1):
        """Make embed showing default image for taxon."""
        lang = await get_lang(ctx)
        _taxon = await ctx.inat_client.taxa.populate(taxon, refresh=True)
        embed = make_image_embed(_taxon, index=index, lang=lang)
        return embed

    async def get_taxa_embed(
        self, ctx: Context, arg: Union[QueryResponse, Taxon], include_ancestors=True
    ):
        """Make embed describing taxa record."""
        formatter_params = {
            "lang": ctx.inat_client.ctx.get_inat_user_default("inat_lang"),
            "max_len": MAX_EMBED_DESCRIPTION_LEN,
            "with_url": False,
        }
        if isinstance(arg, QueryResponse):
            place = arg.place
            if place:
                taxon = await ctx.inat_client.taxa.populate(
                    arg.taxon, preferred_place_id=place.id, refresh=True
                )
            else:
                taxon = await ctx.inat_client.taxa.populate(arg.taxon, refresh=True)
            formatter_params["taxon"] = taxon
            user = arg.user
            title_query_response = copy.copy(arg)
            if user:
                title_query_response.user = None
            elif place:
                title_query_response.place = None
            obs_args = title_query_response.obs_args()
            # i.e. any args other than the ones accounted for in taxon.observations_count
            if [arg for arg in obs_args if arg != "taxon_id"]:
                formatter_params["observations"] = await self.api.get_observations(
                    per_page=0, **obs_args
                )
            formatter = QualifiedTaxonFormatter(
                title_query_response, **formatter_params
            )
        elif isinstance(arg, Taxon):
            taxon = await ctx.inat_client.taxa.populate(arg, refresh=True)
            formatter_params["taxon"] = taxon
            user = None
            place = None
            obs_args = {"taxon_id": taxon.id}
            formatter = TaxonFormatter(**formatter_params)
        else:
            logger.error("Invalid input: %s", repr(arg))
            raise BadArgument("Invalid input.")

        description = formatter.format(
            with_ancestors=include_ancestors, with_title=False
        )

        if user:
            formatted_counts = await format_user_taxon_counts(
                self, user, taxon, **arg.obs_args()
            )
            if formatted_counts:
                description += f"\n{TAXON_COUNTS_HEADER}\n{formatted_counts}"
        elif place:
            formatted_counts = await format_place_taxon_counts(
                self, place, taxon, **arg.obs_args()
            )
            if formatted_counts:
                description += f"\n{TAXON_PLACES_HEADER}\n{formatted_counts}"

        embed = make_taxa_embed(taxon, formatter, description)

        return embed

    async def get_user_project_stats(
        self, project_id, user, category: str = "obs", with_rank: bool = True
    ):
        """Get user's ranked obs & spp stats for a project."""

        async def get_unranked_count(*args, **kwargs):
            _kwargs = {
                "user_id": user.id,
                "per_page": 0,
                **kwargs,
            }
            if project_id:
                _kwargs["project_id"] = project_id
            response = await self.api.get_observations(*args, **_kwargs)
            if response:
                return response["total_results"]
            return "unknown"

        stats = None
        rank = None
        count = 0

        if category == "taxa":
            count = await get_unranked_count("species_counts")
            if with_rank:
                rank = "unranked"
            return (count, rank)

        kwargs = {}
        if category == "spp":
            kwargs["order_by"] = "species_count"
        # TODO: cache for a short while so users can compare stats but not
        # have to worry about stale data.
        if with_rank:
            if project_id:
                kwargs["project_id"] = project_id
            response = await self.api.get_observers_stats(**kwargs)
            stats = response.get("results")
            if stats:
                rank = next(
                    (
                        index + 1
                        for (index, d) in enumerate(stats)
                        if d["user_id"] == user.id
                    ),
                    None,
                )
                if rank:
                    ranked = stats[rank - 1]
                    count = (
                        ranked["species_count"]
                        if category == "spp"
                        else ranked["observation_count"]
                    )
        if not (with_rank and rank):
            if category == "spp":
                count = await get_unranked_count("species_counts", hrank="species")
            else:
                count = await get_unranked_count()  # obs
        if with_rank and not rank:
            rank = ">500" if count > 0 else "unranked"
        return (count, rank)

    async def get_user_server_projects_stats(self, ctx, user):
        """Get a user's stats for the server's main event projects."""
        event_projects = None
        if ctx.guild:
            event_projects = await self.config.guild(ctx.guild).event_projects()
        if not event_projects:
            # No projects defined; implicit `ever` project for all-time stats
            event_projects = {"ever": {"project_id": 0, "main": True}}
        projects_by_id = {
            int(event_projects[prj]["project_id"]): prj
            for prj in event_projects
            if event_projects[prj].get("main")
        }
        project_ids = [project_id for project_id in projects_by_id if project_id]
        projects = await self.api.get_projects(project_ids, refresh_cache=True)
        stats = []
        for project_id in projects_by_id:
            if project_id and project_id not in projects:
                continue
            # Project id 0 is a pseudo-project consisting of just one person
            # - this allows a server to define user's all-time stats to put in
            #   `,me` without a project to track them
            # - set up this special stats item with:
            #   `,inat set event ever 0 true`
            # - note that
            if project_id:
                user_project = UserProject.from_json(projects[project_id]["results"][0])
                is_member = user.id in user_project.observed_by_ids()
            else:
                is_member = True
            if is_member:
                abbrev = projects_by_id[int(project_id)]
                obs_stats = await self.get_user_project_stats(
                    project_id, user, with_rank=False
                )
                spp_stats = await self.get_user_project_stats(
                    project_id, user, category="spp", with_rank=False
                )
                taxa_stats = await self.get_user_project_stats(
                    project_id, user, category="taxa", with_rank=False
                )
                emoji = event_projects[abbrev].get("emoji")
                stats.append(
                    (project_id, abbrev, emoji, obs_stats, spp_stats, taxa_stats)
                )
        return stats

    async def make_stats_embed(self, member, user, project):
        """Make an embed for user showing stats for a project."""
        embed = make_embed(
            title=escape_markdown(project.title),
            url=project.url,
            description=member.mention,
        )
        project_id = project.id
        obs_count, obs_rank = await self.get_user_project_stats(project_id, user)
        spp_count, spp_rank = await self.get_user_project_stats(
            project_id, user, category="spp"
        )
        taxa_count, _taxa_rank = await self.get_user_project_stats(
            project_id, user, category="taxa"
        )
        obs_args = {"project_id": project.id, "user_id": user.id}
        obs_url = obs_url_from_v1(
            {**obs_args, "view": "observations", "verifiable": "any"}
        )
        spp_url = obs_url_from_v1(
            {**obs_args, "view": "species", "verifiable": "any", "hrank": "species"}
        )
        taxa_url = obs_url_from_v1({**obs_args, "view": "species", "verifiable": "any"})
        fmt = (
            f"[{obs_count:,}]({obs_url}) (#{obs_rank}) / "
            f"[{spp_count:,}]({spp_url}) (#{spp_rank}) / "
            f"[{taxa_count:,}]({taxa_url})"
        )
        embed.add_field(
            name="Obs (rank) / Spp (rank) / Leaf taxa", value=fmt, inline=True
        )
        return embed
