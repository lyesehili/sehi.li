// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {AudienceDemo, AudienceWallet} from "./AudienceDemo.sol";
import {DemoDeposit} from "../src/DemoDeposit.sol";
import {LoanMarketplace} from "./LoanMarketplace.sol";

interface Vm {
    function prank(address) external;
    function expectRevert() external;
    function warp(uint256) external;
    function chainId(uint256) external;
}

contract AudienceDemoTest {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    bytes32 private constant FIRST = keccak256("first loan");
    bytes32 private constant SECOND = keccak256("second loan");
    bytes32 private constant VISITOR = keccak256("visitor");
    uint256 private constant UNIT = 1e18;
    AudienceDemo private demo;

    event PurchaseGas(uint256 first, uint256 steady, uint256 total, uint256 maximum);

    function setUp() public {
        demo = new AudienceDemo(address(this));
    }

    function testTwoHundredInvestorWalletsFundExactlyTwentyThousand() public {
        demo.open(FIRST, 20_000, 100, 1);
        for (uint256 start = 1; start <= 200; start += 10) {
            bytes32[] memory batch = new bytes32[](10);
            for (uint256 offset; offset < 10; ++offset) batch[offset] = bytes32(start + offset);
            demo.provision(FIRST, batch);
        }
        uint256 used;
        uint256 first;
        uint256 steady;
        uint256 maximum;
        for (uint256 i = 1; i <= 200; ++i) {
            uint32 amount = i == 200 ? 99 : 100;
            bytes32 id = bytes32(i);
            address wallet = demo.walletAddress(FIRST, id);
            uint256 before = gasleft();
            demo.invest(FIRST, id, amount);
            uint256 spent = before - gasleft();
            used += spent;
            if (i == 1) first = spent;
            if (i == 2) steady = spent;
            if (spent > maximum) maximum = spent;
            require(demo.loans().balanceOf(wallet, 1) == amount * UNIT, "wrong participation");
            require(demo.deposit().balanceOf(wallet) == (100 - amount) * UNIT, "wrong cash");
            require(!demo.loans().hasRole(demo.loans().INVESTOR_ROLE(), wallet), "residual role");
        }
        emit PurchaseGas(first, steady, used, maximum);
        (,,,, uint32 target,, uint32 seeded, uint32 funded, uint16 investors) = demo.active();
        require(funded == target && seeded == 1 && investors == 200, "incorrect totals");
        require(demo.deposit().balanceOf(address(demo.loans())) == 20_000 * UNIT, "escrow mismatch");
        require(demo.loans().getLoan(1).subscribed == 20_000 * UNIT, "market mismatch");
        vm.expectRevert();
        demo.invest(FIRST, VISITOR, 1);

        demo.open(SECOND, 20_000, 120, 0);
        address previous = demo.walletAddress(FIRST, bytes32(uint256(1)));
        require(previous != demo.walletAddress(SECOND, bytes32(uint256(1))), "wallet reused");
        require(demo.loans().balanceOf(previous, 1) == 100 * UNIT, "history changed");
        vm.expectRevert();
        demo.invest(FIRST, VISITOR, 10);
        vm.expectRevert();
        demo.open(FIRST, 20_000, 100, 0);
    }

    function testReplayAndFailedPurchaseDoNotChangeBalances() public {
        demo.open(FIRST, 100, 60, 0);
        address wallet = demo.walletAddress(FIRST, VISITOR);
        vm.expectRevert();
        demo.invest(FIRST, VISITOR, 61);
        require(wallet.code.length == 0 && demo.deposit().balanceOf(wallet) == 0, "failed allocation escaped");
        _provision(VISITOR);
        require(demo.deposit().balanceOf(wallet) == 60 * UNIT, "cash missing before purchase");
        vm.expectRevert();
        _provision(VISITOR);
        demo.invest(FIRST, VISITOR, 30);
        vm.expectRevert();
        demo.invest(FIRST, VISITOR, 10);
        require(demo.deposit().balanceOf(wallet) == 30 * UNIT, "cash charged twice");
        require(demo.loans().balanceOf(wallet, 1) == 30 * UNIT, "tokens minted twice");
        bytes32 next = bytes32(uint256(2));
        _provision(next);
        _provision(bytes32(uint256(3)));
        demo.invest(FIRST, next, 60);
        vm.expectRevert();
        demo.invest(FIRST, bytes32(uint256(3)), 11);
        require(demo.loans().getLoan(1).subscribed == 90 * UNIT, "failed purchase changed progress");
        demo.invest(FIRST, bytes32(uint256(3)), 10);
    }

    function testUnauthorizedMintPurchaseLoanAndWalletUseRevert() public {
        demo.open(FIRST, 100, 100, 0);
        address actor = address(0x1234);
        address wallet = demo.walletAddress(FIRST, VISITOR);
        vm.expectRevert();
        vm.prank(actor);
        demo.invest(FIRST, VISITOR, 1);
        vm.expectRevert();
        vm.prank(actor);
        demo.open(SECOND, 100, 100, 0);
        DemoDeposit cash = demo.deposit();
        LoanMarketplace market = demo.loans();
        vm.expectRevert();
        vm.prank(actor);
        cash.mint(actor, UNIT);
        _provision(VISITOR);
        demo.invest(FIRST, VISITOR, 20);
        vm.expectRevert();
        vm.prank(actor);
        AudienceWallet(wallet).subscribe(1, UNIT);
        vm.expectRevert();
        vm.prank(actor);
        market.subscribe(1, UNIT);
    }

    function _provision(bytes32 identity) private {
        bytes32[] memory investors = new bytes32[](1);
        investors[0] = identity;
        demo.provision(FIRST, investors);
    }

    function testPublicChainFixesSarahTarget() public {
        vm.chainId(421614);
        vm.expectRevert();
        demo.open(FIRST, 100, 100, 0);
        demo.open(FIRST, 20_000, 100, 0);
    }

    function testExpiryAndInvalidSettings() public {
        vm.expectRevert();
        demo.open(FIRST, 100, 100, 100);
        vm.expectRevert();
        demo.open(FIRST, 20_000, 1, 0);
        vm.expectRevert();
        demo.open(bytes32(0), 100, 100, 0);
        demo.open(FIRST, 100, 100, 0);
        vm.warp(block.timestamp + 6 hours);
        vm.expectRevert();
        demo.invest(FIRST, VISITOR, 20);
        require(demo.loans().getLoan(1).status == LoanMarketplace.Status.Open, "unexpected loan transition");
    }
}
